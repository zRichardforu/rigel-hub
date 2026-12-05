"""Tests for GGUF binary inspection, split grouping, projector matching, and memory estimation."""

from __future__ import annotations

from pathlib import Path

from backend.config.schema import AppConfig
from backend.models.catalog import ModelCatalog
from backend.models.gguf_meta import inspect_gguf
from backend.models.memory import estimate_memory
from backend.models.router import route_model
from tests.conftest import write_synthetic_gguf


def test_gguf_metadata_and_array_kv_heads(tmp_path: Path):
    p = write_synthetic_gguf(
        tmp_path / "gemma-test.gguf",
        {
            "general.architecture": "gemma4",
            "general.type": "model",
            "general.name": "Gemma Test 26B",
            "general.size_label": "26B-A4B",
            "general.file_type": 24,  # IQ1_S
            "gemma4.context_length": 262144,
            "gemma4.block_count": 30,
            "gemma4.embedding_length": 2816,
            "gemma4.attention.head_count_kv": [8, 8, 2, 8],
            "gemma4.attention.key_length": 512,
        },
    )
    meta = inspect_gguf(p)
    assert meta.valid is True
    assert meta.architecture == "gemma4"
    assert meta.architecture_supported is True
    assert meta.quantization == "IQ1_S"
    assert isinstance(meta.head_count_kv, list)

    est = estimate_memory(meta, total_bytes=4 * 1024**3, context_size=4096, gpu_layers=12)
    assert est.kv_cache_mib > 0
    assert est.fit_status in ("fits_hybrid", "tight_ram", "fits_vram", "exceeds_memory")


def test_unsupported_architecture_flagged(tmp_path: Path):
    p = write_synthetic_gguf(
        tmp_path / "unknown-arch.gguf",
        {
            "general.architecture": "imaginary_arch_xyz",
            "general.name": "FakeModel",
            "general.file_type": 15,
        },
    )
    meta = inspect_gguf(p)
    assert meta.valid is True
    assert meta.architecture_supported is False


def test_catalog_split_grouping_projector_matching_and_no_standalone_mmproj(tmp_path: Path):
    mdir = tmp_path / "models"
    # Split model shards
    write_synthetic_gguf(
        mdir / "sub" / "qwen-split-00001-of-00002.gguf",
        {
            "general.architecture": "qwen3",
            "general.name": "Qwen3 14B",
            "general.size_label": "14B",
            "general.file_type": 24,
            "split.no": 0,
            "split.count": 2,
        },
    )
    write_synthetic_gguf(
        mdir / "sub" / "qwen-split-00002-of-00002.gguf",
        {
            "general.architecture": "qwen3",
            "general.name": "Qwen3 14B",
            "general.size_label": "14B",
            "general.file_type": 24,
            "split.no": 1,
            "split.count": 2,
        },
    )
    # Gemma 4 E4B + matching mmproj + Qwen3.5 4B mmproj + Qwen3.8 27B
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.size_label": "7.5B",
            "general.file_type": 15,
        },
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-mmproj-f16.gguf",
        {
            "general.architecture": "clip",
            "general.type": "mmproj",
            "general.name": "Gemma E4B",
            "general.file_type": 1,
        },
    )
    write_synthetic_gguf(
        mdir / "mmproj-model-f16.gguf",
        {
            "general.architecture": "clip",
            "general.type": "mmproj",
            "general.name": "Huihui Qwen3.5 4B Abliterated",
            "clip.projector_type": "qwen3vl_merger",
            "general.file_type": 1,
        },
    )
    write_synthetic_gguf(
        mdir / "Qwen3.8-27B.gguf",
        {
            "general.architecture": "qwen35",
            "general.name": "Qwen3.8-27B",
            "general.size_label": "27B",
            "general.file_type": 28,
        },
    )
    # Duplicate Qwen 2.5 Coder variants
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15},
    )
    write_synthetic_gguf(
        mdir / "WhiteRabbit-Qwen-2.5-Coder-7B-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15},
    )

    cfg = AppConfig()
    cfg.models.directories = [str(mdir)]
    cat = ModelCatalog(cfg)
    entries = cat.scan()

    # Projectors must NEVER appear as selectable models
    filenames = {e.filename for e in entries}
    assert "gemma4-e4b-mmproj-f16.gguf" not in filenames
    assert "mmproj-model-f16.gguf" not in filenames
    assert "qwen-split-00002-of-00002.gguf" not in filenames
    assert len(entries) == 5

    gemma = cat.get("gemma4-e4b-Q4_K_M.gguf")
    assert gemma is not None and gemma.vision_supported is True
    assert gemma.projector_name == "gemma4-e4b-mmproj-f16.gguf"

    q27 = cat.get("Qwen3.8-27B.gguf")
    assert q27 is not None and q27.vision_supported is False

    coder = cat.get("Qwen2.5-Coder-7B-Q4_K_M.gguf")
    assert coder is not None and coder.is_duplicate is True

    split = cat.get("sub/qwen-split-00001-of-00002.gguf")
    assert split is not None and len(split.split_files) == 2

    # Routing checks
    chosen_vis, _ = route_model(entries, prompt="describe image", has_images=True)
    assert chosen_vis is not None and chosen_vis.vision_supported is True
    chosen_code, _ = route_model(entries, prompt="write a python function `def fib():`", has_images=False)
    assert chosen_code is not None and chosen_code.profile_key == "qwen25_coder_7b"
    chosen_manual, reason = route_model(
        entries, prompt="write python", has_images=False, manual_model_id=q27.id
    )
    assert chosen_manual is not None and chosen_manual.id == q27.id and reason == "manual"
