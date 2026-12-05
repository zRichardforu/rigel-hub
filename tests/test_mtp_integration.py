"""Focused HUB-1 gates; no model weights, hardware or network required."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Request
from pydantic import ValidationError

from backend.config.schema import AppConfig, SpeculationConfig
from backend.inference import capabilities as discovery
from backend.inference.lifecycle import InferenceManager, build_llama_server_args, build_llama_server_env
from backend.inference.metrics import TurnMetrics, summarize_timings
from backend.inference.speculation import speculation_settings, validate_speculation_profile, validate_speculation_request
from backend.main import create_app
from backend.api.deps import require_auth
from backend.models.catalog import CatalogEntry, ModelCatalog, _default_profile_for_model
from backend.models.gguf_meta import GGUFMetadata, inspect_gguf
from backend.models.memory import estimate_memory
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


HELP = """--spec-type none,draft-mtp
--spec-draft-n-max N --spec-draft-n-min N --spec-draft-p-min P
--spec-draft-sampling {greedy,probabilistic}
--device D --split-mode M --fit F --no-repack --no-warmup -lm mmap
--parallel N --cpu-moe --moe-cache-mib N --moe-cache-cpu-share P
"""


def same_loop_auth(app):
    # Execute the real security dependency; avoid this sandbox's broken thread wakeup socket.
    async def auth(request: Request):
        return require_auth(request)
    app.dependency_overrides[require_auth] = auth


def reference():
    meta = GGUFMetadata(path=Path("reference.gguf"), valid=True, architecture="qwen35moe", quantization="Q4_K_M",
                        name="Qwen3.6", size_label="35B-A3B", block_count=41, embedding_length=2048,
                        expert_count=256, expert_used_count=8, head_count_kv=2, key_length=256, value_length=256,
                        nextn_predict_layers=1, nextn_tensor_count=20, nextn_inventory_complete=True,
                        nextn_routed_bytes=855638016, nextn_other_bytes=42317824)
    key, label, purpose, profile = _default_profile_for_model(meta, 22285080192)
    profile["device"] = "Vulkan1"  # Explicit synthetic device selection for this fixture.
    profile["speculation"] = SpeculationConfig(mode="fixed", mtp_cache_mib=128).model_dump()
    entry = CatalogEntry(id="reference.gguf", path=meta.path, filename=meta.path.name, label=label, purpose=purpose,
                         profile_key=key, architecture=meta.architecture, architecture_supported=True,
                         quantization=meta.quantization, size_label=meta.size_label, total_bytes=22285080192,
                         split_files=[meta.path], projector_path=None, projector_name=None, vision_supported=False,
                         effective_profile=profile, mtp_support={"reference_candidate": True})
    flags = {m.group(1).lower() for m in discovery._CLI_FLAG_RE.finditer(HELP)}
    caps = discovery.BackendCapabilities(binary_found=True, supports_draft_mtp=True,
        draft_sampling_modes={"greedy", "probabilistic"}, supports_adaptive_mtp=True,
        supports_mtp_cache_partition=True, supports_out_of_core_moe=True, supports_memory_ledger=True,
        supports_expert_streaming=True, supports_device_select=True, supports_fit_flag=True,
        supports_no_repack=True, cli_flags=flags)
    return meta, entry, caps


@pytest.mark.parametrize("help_text,markers,expected", [
    (HELP, True, True), ("--spec-type none,draft-simple", True, False),
    ("--spec-type none,draft-mtp", True, False), (HELP, False, True), ("", True, False),
])
def test_backend_discovery_requires_help_not_elf(tmp_path, monkeypatch, help_text, markers, expected):
    binary = tmp_path / "llama-server"
    binary.write_bytes(b"mock executable")
    binary.chmod(0o700)
    discovery.clear_capabilities_cache()
    def run(args, **kw):
        return SimpleNamespace(returncode=0, stdout=help_text if args[-1] == "--help" else "", stderr="")
    monkeypatch.setattr(discovery.subprocess, "run", run)
    monkeypatch.setattr(discovery, "_scan_elf_features", lambda _: {
        "GGML_RIGEL_EXPERT_SOURCE", "GGML_RIGEL_MEMORY_MODE", "GGML_RIGEL_ADAPTIVE_MTP",
        "GGML_RIGEL_EXPERT_MTP_CACHE_MIB", "rigel_mtp"} if markers else set())
    caps = discovery.probe_backend_capabilities(binary)
    assert caps.supports_draft_mtp is expected
    assert caps.supports_adaptive_mtp is (expected and markers)
    assert caps.supports_mtp_cache_partition is (expected and markers)
    assert "unverified" in caps.to_dict()["mtp_evidence"]
    assert caps.draft_sampling_modes == ({"greedy", "probabilistic"} if help_text == HELP else set())


def test_nextn_metadata_and_tensor_inventory(tmp_path):
    path = write_synthetic_gguf(tmp_path / "arbitrary.gguf", {
        "general.architecture": "qwen35moe", "qwen35moe.block_count": 3,
        "qwen35moe.nextn_predict_layers": 1,
    }, tensor_count=2)
    header = path.read_bytes()[:-1024]
    tensors = bytearray()
    for name, dims, typ in (("blk.2.ffn_up_exps.weight", (32, 8, 2), 8), ("blk.2.nextn_eh_proj.weight", (64, 32), 1)):
        raw = name.encode()
        tensors.extend(struct.pack("<Q", len(raw)) + raw + struct.pack("<I", len(dims)))
        tensors.extend(struct.pack("<" + "Q" * len(dims), *dims) + struct.pack("<IQ", typ, 0))
    path.write_bytes(header + tensors)
    meta = inspect_gguf(path)
    assert meta.valid and meta.nextn_inventory_complete
    assert meta.nextn_predict_layers == 1 and meta.nextn_tensor_count == 2
    assert meta.nextn_routed_bytes == 544 and meta.nextn_other_bytes == 4096
    cfg = AppConfig()
    cfg.models.directories = [str(tmp_path)]
    entry = ModelCatalog(cfg).scan()[0]
    assert not entry.mtp_support["reference_candidate"]
    assert speculation_settings(entry.effective_profile).mode == "off"
    # A model name claiming MTP cannot enable it without NextN metadata.
    ordinary = inspect_gguf(write_synthetic_gguf(tmp_path / "Qwen3.6-MTP.gguf", {"general.architecture": "qwen35moe"}))
    assert ordinary.nextn_predict_layers == 0


@pytest.mark.parametrize("settings", [
    {"mode": "unknown"}, {"max_draft_length": 3}, {"max_draft_length": 1, "min_draft_length": 2},
    {"confidence_threshold": float("nan")}, {"mode": "adaptive", "min_draft_length": 1},
    {"mode": "adaptive", "confidence_threshold": 0.1}, {"mode": "adaptive", "draft_sampling": "probabilistic"},
    {"env": {"BAD": "1"}},
])
def test_typed_settings_reject_incompatible_values(settings):
    with pytest.raises(ValidationError):
        SpeculationConfig(**settings)


def test_launch_arguments_and_model_switch_environment_isolation(monkeypatch):
    _, entry, caps = reference()
    cfg = AppConfig()
    for name in ("GGML_RIGEL_ADAPTIVE_MTP", "GGML_RIGEL_EXPERT_MTP_CACHE_MIB", "GGML_RIGEL_EXPERT_SOURCE",
                 "GGML_RIGEL_HOST_MIB", "LLAMA_ARG_MODEL_DRAFT", "LLAMA_ARG_SPEC_TYPE", "LLAMA_ARG_SPEC_DRAFT_SAMPLING",
                 "LLAMA_ARG_N_PARALLEL", "LLAMA_MOE_CACHE_TRACE", "GGML_VK_RIGEL_SCALED_MATMUL"):
        monkeypatch.setenv(name, "incompatible")
    args = build_llama_server_args(Path("/mock/llama-server"), entry, cfg, caps)
    env = build_llama_server_env(entry, cfg, model_sha256="test")
    assert args[args.index("--spec-type") + 1] == "draft-mtp"
    assert args[args.index("--spec-draft-n-max") + 1] == "2"
    assert args[args.index("--spec-draft-n-min") + 1] == "0"
    assert args[args.index("--spec-draft-sampling") + 1] == "greedy"
    assert args[args.index("--moe-cache-mib") + 1] == "512"
    assert env["GGML_RIGEL_ADAPTIVE_MTP"] == "0" and env["GGML_RIGEL_EXPERT_MTP_CACHE_MIB"] == "128"
    assert env["GGML_RIGEL_HOST_MIB"] == "11264" and env["GGML_RIGEL_VULKAN1_MIB"] == "3584"
    assert env["GGML_RIGEL_EXPERT_CACHE_MIB"] == "1024"
    assert not any(k.startswith("LLAMA_ARG_") for k in env)
    entry.effective_profile["speculation"]["mode"] = "adaptive"
    with pytest.raises(ValueError, match="temperature exactly 0"):
        build_llama_server_args(Path("/mock/server"), entry, cfg, caps)
    entry.effective_profile["temperature"] = 0
    assert build_llama_server_env(entry, cfg)["GGML_RIGEL_ADAPTIVE_MTP"] == "1"
    entry.effective_profile = {"speculation": {"mode": "off"}}
    off_env = build_llama_server_env(entry, cfg)
    assert not any(k.startswith(("GGML_RIGEL_", "LLAMA_ARG_", "GGML_VK_RIGEL_")) for k in off_env)
    assert build_llama_server_args(Path("/mock/server"), entry, cfg, caps)[-2:] == ["--spec-type", "none"]
    assert "--spec-type" not in build_llama_server_args(Path("/old/server"), entry, cfg, discovery.BackendCapabilities())


def memory(meta, **overrides):
    return estimate_memory(meta, total_bytes=22285080192, context_size=2048, gpu_layers=99,
        kv_type_k="f16", kv_type_v="f16", cpu_moe=True, moe_cache_mib=512, expert_source="read",
        expert_cache_mib=1024, backend_supports_out_of_core=True,
        **{"speculation": {"mode": "fixed", "mtp_cache_mib": 128}, "rigel_host_mib": 11264, "rigel_vram_mib": 3584, **overrides})


def test_mtp_memory_adds_buffers_without_resident_routed_banks():
    meta, _, _ = reference()
    fixed = memory(meta)
    off = memory(meta, speculation={"mode": "off"})
    assert fixed.fit_status != "exceeds_memory", fixed.admission_reason
    assert fixed.host_cache_mib == off.host_cache_mib == 1024
    assert fixed.gpu_cache_mib == 512 and fixed.mtp_partition_mib == 128
    assert fixed.estimated_vram_mib > off.estimated_vram_mib
    assert fixed.estimated_ram_mib - off.estimated_ram_mib < 3
    assert fixed.mtp_components_mib["nextn_virtual_routed"] == 816
    assert fixed.mapped_file_mib == off.mapped_file_mib
    assert memory(meta, rigel_vram_mib=3000).fit_status == "exceeds_memory"
    assert memory(meta, rigel_host_mib=1000).fit_status == "exceeds_memory"
    assert memory(meta, speculation={"mode": "fixed", "mtp_cache_mib": 1024}).fit_status == "exceeds_memory"
    meta.nextn_inventory_complete = False
    assert memory(meta).fit_status == "exceeds_memory"


@pytest.mark.parametrize("change,match", [
    ({"temperature": 0.6}, "temperature"), ({"n": 2}, "one completion"),
    ({"tools": [{}]}, "tool orchestration"), ({"tool_choice": "required"}, "tool orchestration"),
    ({"response_format": {"type": "json_object"}}, "constrained"), ({"grammar": "root ::= 'x'"}, "constrained"),
    ({"messages": [{"role": "tool", "content": "42"}]}, "tool-result"),
    ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, "multimodal"),
])
def test_adaptive_request_rejection_never_changes_sampling(change, match):
    payload = {"temperature": 0, "messages": [{"role": "user", "content": "hello"}], **change}
    saved = deepcopy(payload)
    with pytest.raises(ValueError, match=match):
        validate_speculation_request({"speculation": {"mode": "adaptive"}}, payload)
    assert payload == saved


@pytest.mark.asyncio
async def test_startup_reload_waits_for_turn_lock(tmp_path):
    _, entry, _ = reference()
    entry.effective_profile["speculation"] = {"mode": "off"}
    manager = InferenceManager(AppConfig(), data_dir=tmp_path, logs_dir=tmp_path, external_base_url="http://mock")
    manager.client.health = AsyncMock(return_value=True)
    manager.client.props = AsyncMock(return_value={})
    async with manager.acquire_turn_lock():
        await manager.ensure_loaded(entry)
    old_key = manager._active_startup_key
    updated = deepcopy(entry)
    updated.effective_profile["context"] = 4096
    entered = asyncio.Event()
    async def reload():
        async with manager.acquire_turn_lock():
            entered.set()
            await manager.ensure_loaded(updated)
    async with manager.acquire_turn_lock():
        task = asyncio.create_task(reload())
        await asyncio.sleep(0)
        assert not entered.is_set() and manager._active_startup_key == old_key
    await task
    assert entered.is_set() and manager._active_startup_key != old_key
    assert manager.active_model.effective_profile["context"] == 4096


def test_metrics_scopes_and_missing_telemetry():
    timings = {"prompt_n": 4, "predicted_n": 3, "predicted_ms": 100, "predicted_per_second": 20,
        "draft_n": 2, "draft_n_accepted": 1, "draft_verification_passes": 1,
        "rigel_mtp": {"configured_max": 2, "effective_length": 1, "decision_reason": "cooldown",
                      "groups": {"target": {"generation_read_bytes": 100}, "mtp": {"generation_read_bytes": 20}}}}
    assert summarize_timings(timings)["rigel_mtp"] == timings["rigel_mtp"]
    turn = TurnMetrics()
    turn.add(timings, 12)
    total = turn.add(timings, 7, label="synthesis")
    assert total["completion_tokens"] == 6 and total["prompt_tokens"] == 8
    assert total["draft_n"] == 4 and total["draft_n_accepted"] == 2 and total["draft_acceptance"] == 0.5
    assert total["ttft_ms"] == 12 and total["step_count"] == 2
    assert total["mtp_turn_totals"]["generation_logical_read_bytes_per_emitted"] == 60
    assert "rigel_mtp" not in total  # length/headroom remain per-step observations
    assert summarize_timings(None) == {"ttft_ms": None}
    total = turn.add({"predicted_n": 5})
    assert total["completion_tokens"] == 11 and total["draft_n"] is None
    assert total["gen_tps"] is None and "mtp_turn_totals" not in total


@pytest.mark.asyncio
async def test_public_profile_rejects_cli_flags_and_unsupported_mtp(tmp_path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(mdir / "model.gguf", {"general.architecture": "llama"})
    (tmp_path / "config.toml").write_text(f'[auth]\nenabled=false\n[models]\ndirectories=["{mdir}"]\n')
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url="http://mock")
    same_loop_auth(app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub") as client:
        assert (await client.put("/api/models/model.gguf/profile", json={"extra_args": ["--grammar", "bad"]})).status_code == 422
        assert (await client.put("/api/models/model.gguf/profile", json={"speculation": {"mode": "fixed"}})).status_code == 422
        assert (await client.put("/api/models/model.gguf/profile", json={"temperature": 0.2})).status_code == 200
        assert (await client.get("/api/models")).json()["models"][0]["profile"]["temperature"] == 0.2


@pytest.mark.parametrize("protocol", ["native", "fallback", "qwen_xml"])
@pytest.mark.asyncio
async def test_mock_stream_tool_orchestration_and_whole_turn_metrics(tmp_path, protocol):
    mdir = tmp_path / "models"
    write_synthetic_gguf(mdir / "gemma4-e4b.gguf", {"general.architecture": "gemma4", "general.name": "Gemma E4B"})
    (tmp_path / "config.toml").write_text(f'[auth]\nenabled=false\n[models]\ndirectories=["{mdir}"]\n')
    mock = MockInferenceState()
    if protocol == "native":
        tool_chunks = [{"tool_calls": [{"index": 0, "id": "call_search", "function": {"name": "web_search", "arguments": '{"query":'}}]},
                       {"tool_calls": [{"index": 0, "function": {"arguments": '"rigel"}'}}]}]
    else:
        mock.supports_tools = False
        text = ('<rigel_tool>{"name":"web_search","arguments":{"query":"rigel"}}</rigel_tool>' if protocol == "fallback"
                else '<tool_call><function=web_search><parameter=query>rigel</parameter></function></tool_call>')
        tool_chunks = [{"content": text[i:i + 3]} for i in range(0, len(text), 3)]
    mock.next_chunks = [tool_chunks, [{"reasoning": "Checking evidence."}, {"content": "Result [1]."}]]
    mock.next_timings = [{"prompt_n": 10, "predicted_n": 4, "draft_n": 2, "draft_n_accepted": 1,
                          "rigel_mtp": {"configured_max": 2, "effective_length": 1, "decision_reason": "cooldown"}},
                         {"prompt_n": 20, "predicted_n": 6}]
    srv, _, url = start_mock_inference(mock)
    def search(request):
        return httpx.Response(200, json={"results": [{"url": "https://example.org", "title": "Result", "content": "Evidence"}]})
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path,
                         external_inference_url=url, searx_transport=httpx.MockTransport(search), resolve_dns=False)
        same_loop_auth(app)
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub") as client:
            cid = (await client.post("/api/conversations", json={"title": "Test"})).json()["conversation"]["id"]
            response = await client.post("/api/chat/stream", json={"conversation_id": cid, "model_id": "gemma4-e4b.gguf", "text": "Research Rigel using web search"})
            events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
            assert response.status_code == 200
            assert any(e["type"] == "tool_result" for e in events), events
            done = next(e for e in events if e["type"] == "done")
            assert done["status"] == "completed" and done["metrics"]["step_count"] == 2
            assert done["metrics"]["completion_tokens"] == 10 and done["metrics"]["prompt_tokens"] == 30
            assert done["metrics"]["inference_steps"][0]["rigel_mtp"]["effective_length"] == 1
            assert done["metrics"]["draft_n"] is None
            assert mock.requests_seen[0]["tool_choice"] == "auto" if protocol == "native" else "tools" not in mock.requests_seen[0]
            second = mock.requests_seen[1]["messages"]
            if protocol == "native":
                assert any(m.get("tool_call_id") == "call_search" for m in second)
                assert any(m.get("tool_calls", [{}])[0].get("id") == "call_search" for m in second)
            visible = "".join(e.get("delta", "") for e in events if e["type"] == "delta")
            assert "<tool_call>" not in visible and "<rigel_tool>" not in visible
            assert any(e["type"] == "reasoning" for e in events)
            persisted = (await client.get(f"/api/conversations/{cid}")).json()["messages"][-1]
            saved = json.loads(persisted["orchestration_meta_json"])["inference_metrics"]
            assert saved["completion_tokens"] == 10
    finally:
        srv.shutdown()
