"""Tests for model lifecycle state transitions, argument building, and mock server streaming."""

from __future__ import annotations

from pathlib import Path
import pytest

from backend.config.schema import AppConfig
from backend.inference.lifecycle import InferenceManager, ModelState, build_llama_server_args
from backend.models.catalog import ModelCatalog
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def test_build_llama_server_args_includes_rigel_moe_flags(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "Qwen3.6-35B-A3B.gguf",
        {
            "general.architecture": "qwen35moe",
            "general.name": "Qwen3.6 35B A3B",
            "general.size_label": "35B-A3B",
            "general.file_type": 15,
            "qwen35moe.expert_count": 128,
        },
    )
    cfg = AppConfig()
    cfg.models.directories = [str(mdir)]
    entry = ModelCatalog(cfg).scan()[0]
    args = build_llama_server_args(Path("/usr/bin/llama-server"), entry, cfg)
    assert "--cpu-moe" in args
    assert "--metrics" in args
    assert "--props" in args
    assert "-ctk" in args and "q8_0" in args


@pytest.mark.asyncio
async def test_lifecycle_load_unload_and_unreachable_failure(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "llama3.2-1b.gguf",
        {"general.architecture": "llama", "general.name": "Llama 3.2 1B", "general.file_type": 7},
    )
    cfg = AppConfig()
    cfg.models.directories = [str(mdir)]
    entry = ModelCatalog(cfg).scan()[0]

    srv, mstate, url = start_mock_inference(MockInferenceState())
    try:
        mgr = InferenceManager(
            cfg,
            data_dir=tmp_path / "data",
            logs_dir=tmp_path / "logs",
            external_base_url=url,
        )
        assert mgr.state == ModelState.UNLOADED
        async with mgr.acquire_turn_lock():
            await mgr.ensure_loaded(entry)
            assert mgr.state == ModelState.READY
            assert mgr.supports_native_tools() is True
            assert mgr.active_context_size() == 4096

        await mgr.unload()
        assert mgr.state == ModelState.UNLOADED

        mstate.healthy = False
        with pytest.raises(RuntimeError):
            await mgr.ensure_loaded(entry)
        assert mgr.state == ModelState.FAILED
    finally:
        srv.shutdown()
