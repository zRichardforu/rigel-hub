"""Phase 6 regression suite: streaming tool parser, hybrid orchestration, artifacts, Rigel admission, proxy/health."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config.schema import AppConfig, SearchConfig, ToolsConfig
from backend.inference.capabilities import BackendCapabilities
from backend.inference.lifecycle import InferenceManager, build_llama_server_args, build_llama_server_env
from backend.main import create_app
from backend.models.catalog import ModelCatalog
from backend.models.memory import estimate_memory
from backend.models.gguf_meta import GGUFMetadata
from backend.models.router import route_model
from backend.search.searxng_client import SearXNGClient
from backend.tools.intent import route_intent_and_tier
from backend.tools.protocol import ToolProtocolStreamFilter, extract_fallback_tool_calls
from backend.tools.sandbox import SandboxExecutor
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_stream_filter_chunk_split_nested_json_and_unclosed_tag():
    filt = ToolProtocolStreamFilter()
    # Real failure pattern from Qwen2.5-Coder-7B (split across tiny chunks, invalid LaTeX \( escape, missing </rigel_tool>)
    stream_text = (
        "Sure, plotting now:\n"
        '<rigel_tool>{"name": "python_execute", "arguments": {"code": '
        '"import matplotlib.pyplot as plt\\n'
        'plt.title(\'Plot of \\( y = x^2 \\)\')\\n'
        'meta = {\\"nested\\": [1, 2]}\\n'
        'plt.show()", "stateful": false}}'
    )
    visible = []
    for i in range(0, len(stream_text), 3):
        visible.append(filt.feed(stream_text[i : i + 3]))
    tail, calls, _errs = filt.flush()
    visible.append(tail)

    joined = "".join(visible)
    assert "<rigel_tool>" not in joined
    assert '"python_execute"' not in joined
    assert "Sure, plotting now:" in joined

    assert len(calls) == 1
    assert calls[0].name == "python_execute"
    assert "plt.title" in calls[0].arguments["code"]


def test_stream_filter_qwen36_xml_and_code_fence_isolation():
    src = (
        "Example format (do not run):\n```xml\n<rigel_tool>{\"name\":\"python_execute\",\"arguments\":{\"code\":\"1+1\"}}</rigel_tool>\n```\n"
        "<tool_call><function=python_execute><parameter=code>\nprint(169**2)\n</parameter></function></tool_call>"
    )
    filt = ToolProtocolStreamFilter()
    vis1 = filt.feed(src)
    vis2, calls, _errs = filt.flush()
    vis = vis1 + vis2
    assert "<tool_call>" not in vis
    assert "<function=" not in vis
    assert "Example format" in vis
    # Code fence example must remain text and NOT execute
    assert len(calls) == 1
    assert calls[0].name == "python_execute"
    assert "169**2" in calls[0].arguments["code"]


def test_fallback_extractor_shares_parser_semantics():
    txt = 'Text before <rigel_tool>{"name":"calculate","arguments":{"expression":"169**2"}}</rigel_tool> text after'
    res = extract_fallback_tool_calls(txt)
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].name == "calculate"
    assert "169**2" == res.tool_calls[0].arguments["expression"]
    assert "<rigel_tool>" not in res.display_text


def test_intent_bilingual_explicit_vs_explanation_only():
    r_exp = route_intent_and_tier(
        "Explain how Matplotlib works.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert r_exp.explicit_tool_requested is False
    assert not r_exp.deterministic_calls

    r_exp_ru = route_intent_and_tier(
        "Объясни, как работает matplotlib.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert r_exp_ru.explicit_tool_requested is False

    r_py = route_intent_and_tier(
        "Use python tool that you have and calculate 169**2",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert r_py.explicit_tool_requested is True
    assert r_py.explicit_python_requested is True
    assert any(name in ("python_execute", "calculate") for name, _ in r_py.deterministic_calls)

    r_plot = route_intent_and_tier(
        "Draw me a func like y=x^2 with matplotlib tool and show me it.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert r_plot.explicit_tool_requested is True
    assert any(name == "plot_function" for name, _ in r_plot.deterministic_calls)

    r_plot_ru = route_intent_and_tier(
        "Построй график y = x^2 с помощью matplotlib и покажи мне его.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert r_plot_ru.explicit_tool_requested is True
    assert any(name == "plot_function" for name, _ in r_plot_ru.deterministic_calls)


@pytest.mark.asyncio
async def test_sandbox_multi_plt_show_csv_svg_sanitization(tmp_path: Path):
    sb = SandboxExecutor(
        ToolsConfig(),
        artifacts_dir=tmp_path / "artifacts",
        sessions_dir=tmp_path / "sessions",
    )
    code = """
import numpy as np, pandas as pd, matplotlib.pyplot as plt
x = np.linspace(-3, 3, 50)
plt.figure(); plt.plot(x, x**2); plt.title("График y=x²"); plt.show(); plt.close()
plt.figure(); plt.plot(x, np.cos(x)); plt.title("cos(x)"); plt.show()
pd.DataFrame({"n": [1, 2, 3], "sq": [1, 4, 9]}).to_csv("squares.csv", index=False)
open("vec.svg", "w").write('<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(2)</script><foreignObject>bad</foreignObject><a href="javascript:alert(3)"><rect width="10" height="10"/></a></svg>')
open("summary.json", "w").write('{"ok": true, "count": 3}')
print("ALL_OK")
"""
    res = await sb.execute(code)
    assert res.ok is True
    assert res.exit_code == 0
    assert res.duration_ms > 0
    assert "timeout_s" in res.limits
    names = {a.filename for a in res.artifacts}
    assert any(n.endswith(".png") for n in names)
    assert len([a for a in res.artifacts if a.mime_type == "image/png"]) == 2
    assert "squares.csv" in names
    assert "summary.json" in names
    svg_art = next(a for a in res.artifacts if a.filename == "vec.svg")
    svg_txt = svg_art.storage_path.read_text(encoding="utf-8")
    assert "<script" not in svg_txt.lower()
    assert "onload" not in svg_txt.lower()
    assert "foreignobject" not in svg_txt.lower()
    assert "javascript:" not in svg_txt.lower()


def test_chat_stream_recovers_empty_response_and_isolates_protocol_markers(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15, "tokenizer.chat_template": "{{ messages }}"},
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")
    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
        client = TestClient(app)
        csrf = _setup_and_login(client)
        conv = client.post("/api/conversations", json={"title": "Runtime"}, headers={"X-CSRF-Token": csrf}).json()["conversation"]
        cid = conv["id"]

        # Simulate Gemma4 Message 20 failure: model stops after reasoning with empty content
        mstate.next_chunks = [
            [{"reasoning": "Calling python..."}],
            [{"content": "169**2 = 28561 verified via Python."}],
        ]
        r1 = client.post(
            "/api/chat/stream",
            json={"conversation_id": cid, "model_id": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf", "text": "Use python tool to calculate 169**2"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r1.status_code == 200
        events1 = [json.loads(ln) for ln in r1.text.splitlines() if ln.strip()]
        done1 = [e for e in events1 if e["type"] == "done"][-1]
        assert done1["request_id"].startswith("req_")
        det1 = client.get(f"/api/conversations/{cid}").json()
        asst1 = [m for m in det1["messages"] if m["role"] == "assistant"][-1]
        assert asst1["content"].strip() != ""
        assert "28561" in asst1["content"]

        # Simulate Qwen2.5 Message 22 failure: unclosed <rigel_tool> with \( in title, even on native=True
        mstate.supports_tools = True
        mstate.next_chunks = [
            [
                {
                    "content": 'Plotting:\n<rigel_tool>{"name": "python_execute", "arguments": {"code": "import matplotlib.pyplot as plt\\nplt.plot([0,1],[0,1])\\nplt.title(\'Plot \\(y=x\\)\')\\nplt.show()", "stateful": false}}'
                }
            ],
            [{"content": "Generated the line plot as requested."}],
        ]
        r2 = client.post(
            "/api/chat/stream",
            json={"conversation_id": cid, "model_id": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf", "text": "Plot y=x and save CSV"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r2.status_code == 200
        events2 = [json.loads(ln) for ln in r2.text.splitlines() if ln.strip()]
        assert any(e["type"] == "artifacts" and e.get("artifacts") for e in events2)
        det2 = client.get(f"/api/conversations/{cid}").json()
        asst2 = [m for m in det2["messages"] if m["role"] == "assistant"][-1]
        assert "<rigel_tool>" not in asst2["content"]
        assert len(det2["artifacts"]) >= 1

        # Verify preview + authenticated headers + disk cleanup on conversation delete
        aid = det2["artifacts"][0]["id"]
        art_resp = client.get(f"/api/artifacts/{aid}")
        assert art_resp.status_code == 200
        assert art_resp.headers.get("x-content-type-options") == "nosniff"
        prev_resp = client.get(f"/api/artifacts/{aid}/preview")
        assert prev_resp.status_code == 200
        stored_files = list((tmp_path / "data" / "artifacts").glob("*"))
        assert len(stored_files) >= 1

        del_resp = client.delete(f"/api/conversations/{cid}", headers={"X-CSRF-Token": csrf})
        assert del_resp.status_code == 200
        remaining_files = list((tmp_path / "data" / "artifacts").glob("*"))
        assert len(remaining_files) == 0
    finally:
        srv.shutdown()


def test_rigel_out_of_core_admission_vs_generic_backend_rejection(tmp_path: Path):
    meta = GGUFMetadata(
        path=tmp_path / "Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf",
        valid=True,
        architecture="qwen35moe",
        architecture_supported=True,
        name="Qwen3.6-35B-A3B",
        block_count=41,
        head_count_kv=2,
        key_length=256,
        value_length=256,
        embedding_length=2048,
        expert_count=256,
        expert_used_count=8,
    )
    total_bytes = 22_285_080_192  # ~20.75 GiB

    rigel_est = estimate_memory(
        meta,
        total_bytes=total_bytes,
        context_size=2048,
        gpu_layers=99,
        kv_type_k="f16",
        kv_type_v="f16",
        cpu_moe=True,
        moe_cache_mib=512,
        expert_source="read",
        expert_cache_mib=1024,
        backend_supports_out_of_core=True,
    )
    assert rigel_est.admission_mode == "rigel_out_of_core"
    assert rigel_est.fit_status == "fits_hybrid"
    assert rigel_est.resident_ram_mib < 4000
    assert rigel_est.estimated_vram_mib < 3840

    generic_est = estimate_memory(
        meta,
        total_bytes=total_bytes,
        context_size=2048,
        gpu_layers=99,
        kv_type_k="f16",
        kv_type_v="f16",
        cpu_moe=True,
        moe_cache_mib=512,
        expert_source="read",
        expert_cache_mib=1024,
        backend_supports_out_of_core=False,
    )
    assert generic_est.fit_status == "exceeds_memory"
    assert generic_est.admission_mode == "exceeds_memory"

    # Build CLI args + env matching validated Rigel P4b config
    fake_entry = SimpleNamespace(
        path=meta.path,
        projector_path=None,
        effective_profile={
            "context": 2048,
            "threads": 4,
            "gpu_layers": 99,
            "batch_size": 256,
            "ubatch_size": 64,
            "flash_attention": "on",
            "kv_cache_type_k": "f16",
            "kv_cache_type_v": "f16",
            "device": "Vulkan1",
            "split_mode": "none",
            "fit": "off",
            "no_repack": True,
            "load_mode": "mmap",
            "no_warmup": True,
            "parallel": 1,
            "cpu_moe": True,
            "moe_cache_mib": 512,
            "moe_cache_cpu_share": 0.95,
            "expert_source": "read",
            "expert_cache_mib": 1024,
            "expert_workers": 4,
            "expert_streaming": True,
            "expert_direct": True,
            "rigel_memory_mode": "enforced",
            "rigel_host_mib": 11264,
            "rigel_vram_mib": 3584,
        },
    )
    caps = BackendCapabilities(
        binary_found=True,
        is_rigel_backend=True,
        supports_out_of_core_moe=True,
        supports_expert_source_read=True,
        supports_moe_cache=True,
        supports_no_repack=True,
        supports_device_select=True,
        supports_fit_flag=True,
        cli_flags={"--device", "--split-mode", "--fit", "--no-repack", "-lm", "--no-warmup", "--parallel"},
    )
    args = build_llama_server_args(Path("/bin/llama-server"), fake_entry, AppConfig(), capabilities=caps)
    for required in ("--device", "Vulkan1", "--fit", "off", "--no-repack", "--cpu-moe", "--moe-cache-mib", "512"):
        assert required in args
    env = build_llama_server_env(fake_entry, AppConfig(), model_sha256="a" * 64)
    assert env["GGML_RIGEL_EXPERT_SOURCE"] == "read"
    assert env["GGML_RIGEL_EXPERT_MODEL_SHA256"] == "a" * 64
    assert env["GGML_RIGEL_VULKAN1_MIB"] == "3584"


def test_sticky_routing_and_proxy_immune_health(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(mdir / "gemma4-e4b-Q4_K_M.gguf", {"general.architecture": "gemma4", "general.name": "Gemma E4B", "general.file_type": 15})
    write_synthetic_gguf(mdir / "Qwen3-14B.gguf", {"general.architecture": "qwen3", "general.name": "Qwen3 14B", "general.size_label": "14B", "general.file_type": 15})
    cfg = AppConfig()
    cfg.models.directories = [str(mdir)]
    entries = ModelCatalog(cfg).scan()
    gemma = next(e for e in entries if e.profile_key == "gemma4_e4b")
    qwen14 = next(e for e in entries if e.profile_key == "qwen3_14b")

    chosen, reason = route_model(entries, prompt="hello there", currently_loaded_id=qwen14.id)
    assert chosen.id == qwen14.id
    assert "sticky" in reason or "keep_loaded" in reason

    manual, mreason = route_model(entries, prompt="write python code", currently_loaded_id=qwen14.id, manual_model_id=gemma.id)
    assert manual.id == gemma.id and mreason == "manual"


@pytest.mark.asyncio
async def test_searxng_health_does_not_hang_on_dead_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:19999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:19999")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:19999")
    cli = SearXNGClient(SearchConfig(personal_url="http://127.0.0.1:19991", agent_url="http://127.0.0.1:19992", request_timeout_s=1.0))
    res = await cli.check_health()
    assert res["personal"]["ok"] is False
    assert res["agent"]["ok"] is False
