"""Authority, build identity, device policy and stalled-stream cancellation regressions."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from backend.config import loader
from backend.config.schema import AppConfig
from backend.inference.capabilities import BackendCapabilities
from backend.inference.client import _cancellable_lines
from backend.inference.provenance import source_identity, runtime_identity, inspect_provenance
from backend.inference.rigel import RigelCppBackend, vulkan_budget_key
from backend.inference import lifecycle
from backend.models.catalog import ModelCatalog
from backend.models.memory import estimate_memory
from backend.models.gguf_meta import GGUFMetadata
from tests.conftest import write_synthetic_gguf


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("test binary")
    path.chmod(0o700)
    return path


@pytest.mark.parametrize("build", ["build-vulkan", "build-cpu"])
def test_discovery_never_uses_copy_path_or_path_environment(tmp_path, monkeypatch, build):
    copy = tmp_path / "rigel.cpp_copy"
    monkeypatch.setattr(loader, "REPO_ROOT", copy)
    monkeypatch.setattr(loader, "HUB_ROOT", tmp_path / "rigel-hub")
    obsolete = executable(copy / "build-vulkan/bin/llama-server")
    monkeypatch.setenv("PATH", str(obsolete.parent))
    assert loader.discover_server_binary() is None
    original = executable(tmp_path / "rigel.cpp" / build / "bin/llama-server")
    assert loader.discover_server_binary() == original
    assert loader.discover_server_binary(str(tmp_path / "missing")) is None
    managed = executable(tmp_path / "rigel-hub/data/backends/rigel-vulkan/bin/llama-server")
    assert loader.discover_server_binary() == original
    original.unlink()
    assert loader.discover_server_binary() == managed


@pytest.mark.parametrize("suffix", [".h", ".glsl", ".S", ".cxx"])
def test_provenance_detects_source_library_and_binary_changes(tmp_path, suffix):
    source = tmp_path / "original"
    (source / "src/rigel").mkdir(parents=True)
    (source / "CMakeLists.txt").write_text("project(test)")
    header = source / ("src/rigel/custom" + suffix)
    header.write_text("custom optimization")
    binary = executable(tmp_path / "build/bin/llama-server")
    library = binary.parent / "libllama.so"
    library.write_text("custom inference")
    assert inspect_provenance(binary, source)["status"] == "unverified"
    receipt = binary.parent.parent / "rigel-build.json"
    receipt.write_text(json.dumps({**source_identity(source), **runtime_identity(binary)}))
    assert inspect_provenance(binary, source)["status"] == "verified"
    header.write_text("new custom optimization")
    assert inspect_provenance(binary, source)["status"] == "stale"
    receipt.write_text(json.dumps({**source_identity(source), **runtime_identity(binary)}))
    library.write_text("different runtime")
    assert inspect_provenance(binary, source)["status"] == "stale"


@pytest.mark.parametrize("name", ["Vulkan0", "Vulkan2", "Vulkan15"])
def test_budget_uses_selected_device(name):
    assert vulkan_budget_key(name) == f"GGML_RIGEL_{name.upper()}_MIB"


@pytest.mark.parametrize("name", ["auto", "CPU", "Vulkan16", "Vulkan-1", "Vulkan0;bad"])
def test_budget_rejects_unknown_device(name):
    with pytest.raises(ValueError):
        vulkan_budget_key(name)


def test_adapter_fails_closed_without_gpu_and_without_receipt(tmp_path, monkeypatch):
    cfg = AppConfig()
    cfg.models.directories = [str(tmp_path)]
    write_synthetic_gguf(tmp_path / "llama3.2-1b.gguf", {"general.architecture": "llama", "general.name": "Llama 3.2 1B"})
    caps = BackendCapabilities(binary_found=True, is_rigel_backend=True)
    entry = ModelCatalog(cfg, capabilities=caps).scan()[0]
    adapter = RigelCppBackend(cfg)
    monkeypatch.setattr(adapter, "provenance", lambda: {"status": "stale", "reason": "source changed"})
    with pytest.raises(RuntimeError, match="source changed"):
        adapter.validate_launch(entry)
    monkeypatch.setattr(adapter, "provenance", lambda: {"status": "verified"})
    monkeypatch.setattr(adapter, "capabilities", lambda **kw: caps)
    with pytest.raises(RuntimeError, match="No verified discrete Vulkan device"):
        adapter.validate_launch(entry)


@pytest.mark.asyncio
async def test_cancellation_closes_stream_without_waiting_for_next_token():
    class Stalled(httpx.AsyncByteStream):
        def __init__(self):
            self.closed = False
        async def __aiter__(self):
            await asyncio.Event().wait()
            yield b"never arrives"
        async def aclose(self):
            self.closed = True
    stream = Stalled()
    response = httpx.Response(200, stream=stream)
    cancel = asyncio.Event()
    # Response is closed by the HTTP context in production.
    async def consume():
        try:
            return [line async for line in _cancellable_lines(response, cancel)]
        finally:
            await response.aclose()
    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    cancel.set()
    assert await asyncio.wait_for(task, 0.5) == []
    assert stream.closed


@pytest.mark.parametrize("case", ["legacy", "reused", "owned"])
def test_stale_pid_cleanup_requires_exact_process_identity(tmp_path, monkeypatch, case):
    data = tmp_path / "data"
    data.mkdir()
    binary = executable(tmp_path / "bin/llama-server")
    cfg = AppConfig()
    cfg.inference.binary_path = str(binary)
    saved = {"pid": 6789, "start_ticks": "123", "executable": str(binary), "argv": [str(binary)], "boot_id": "boot"}
    (data / "inference.pid").write_text("6789" if case == "legacy" else json.dumps(saved))
    monkeypatch.setattr(lifecycle, "process_identity", lambda pid: saved if case == "owned" else {**saved, "start_ticks": "999"})
    signals = []
    monkeypatch.setattr(lifecycle.os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    lifecycle.InferenceManager(cfg, data_dir=data, logs_dir=tmp_path / "logs")
    assert len(signals) == (2 if case == "owned" else 0)
    assert not (data / "inference.pid").exists()


@pytest.mark.asyncio
async def test_cancelled_queued_turn_releases_queue_count(tmp_path):
    mgr = lifecycle.InferenceManager(AppConfig(), data_dir=tmp_path, logs_dir=tmp_path / "logs", external_base_url="http://external")
    await mgr._lock.acquire()
    async def queued():
        async with mgr.acquire_turn_lock():
            pass
    task = asyncio.create_task(queued())
    await asyncio.sleep(0)
    assert mgr.queue_depth == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mgr.queue_depth == 0
    mgr._lock.release()


def test_cpu_admission_reserves_repacking_without_counting_virtual_moe_weights():
    meta = GGUFMetadata(path=Path("model.gguf"), architecture="llama", block_count=32)
    repacked = estimate_memory(meta, total_bytes=5 * 1024**3, gpu_layers=0)
    plain = estimate_memory(meta, total_bytes=5 * 1024**3, gpu_layers=0, no_repack=True)
    assert repacked.estimated_ram_mib > plain.estimated_ram_mib + 5000
    assert plain.cpu_repack_allowance_mib == 0
    meta.expert_count = 256
    streamed = estimate_memory(meta, total_bytes=22 * 1024**3, gpu_layers=99, cpu_moe=True,
                               expert_source="read", backend_supports_out_of_core=True, expert_cache_mib=1024)
    assert streamed.cpu_repack_allowance_mib == 0
    assert streamed.estimated_ram_mib < 4000


@pytest.mark.parametrize("reply", ["{}", "[]", '{"schema_version":1,"expert_source":false,"memory_ledger":true}'])
def test_runtime_capabilities_override_legacy_markers(tmp_path, monkeypatch, reply):
    from types import SimpleNamespace
    from backend.inference import capabilities as discovery
    binary = executable(tmp_path / "llama-server")
    discovery.clear_capabilities_cache()
    monkeypatch.setattr(discovery, "_probe_help_text", lambda _: "--rigel-capabilities --cpu-moe --moe-cache-mib")
    monkeypatch.setattr(discovery, "_probe_devices", lambda *_: [])
    monkeypatch.setattr(discovery, "_scan_elf_features", lambda _: {"GGML_RIGEL_EXPERT_SOURCE", "GGML_RIGEL_EXPERT_STREAMING"})
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=reply, stderr="", returncode=0))
    caps = discovery.probe_backend_capabilities(binary)
    assert not caps.supports_expert_source_read
    assert not caps.supports_expert_streaming
    assert not caps.supports_out_of_core_moe
