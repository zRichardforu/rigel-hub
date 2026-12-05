"""Phase 7F regression tests: backend provenance, GGUF architectures, model catalog disambiguation & memory admission."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config.loader import load_config
from backend.inference.provenance import inspect_provenance
from backend.inference.rigel import RigelCppBackend
from backend.main import create_app
from backend.models.catalog import ModelCatalog
from backend.models.gguf_meta import GGUFMetadata, SUPPORTED_ARCHITECTURES
from backend.models.memory import estimate_memory
from tests.conftest import write_synthetic_gguf


def test_supported_architectures_aligned_with_original_rigel_cpp():
    for arch in ("qwen3", "qwen35", "qwen35moe", "gemma4", "kimi-linear", "nanbeige", "glm5-next"):
        assert arch in SUPPORTED_ARCHITECTURES


def test_duplicate_coding_labels_and_colliding_ids_disambiguated(tmp_path: Path):
    dir1 = tmp_path / "models1"
    dir2 = tmp_path / "models2"
    dir1.mkdir()
    dir2.mkdir()

    for d, fname, name in (
        (dir1, "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf", "Qwen2.5-Coder-7B-Instruct"),
        (dir1, "WhiteRabbitNeo-2.5-Qwen-2.5-Coder-7B-Q4_K_M.gguf", "WhiteRabbitNeo-2.5-Qwen-2.5-Coder-7B"),
        (dir1, "shared.gguf", "Custom One"),
        (dir2, "shared.gguf", "Custom Two"),
        (dir1, "qwen3-4b-abliterated-q4_k_m.gguf", "Qwen3 4B Abliterated"),
    ):
        write_synthetic_gguf(
            d / fname,
            {
                "general.architecture": "qwen2" if "Coder" in fname else "qwen3",
                "general.name": name,
                "qwen2.block_count": 28,
                "qwen2.embedding_length": 3584,
                "qwen2.attention.head_count_kv": 4,
                "qwen2.attention.key_length": 128,
                "qwen3.block_count": 36,
                "qwen3.embedding_length": 2560,
                "qwen3.attention.head_count_kv": 8,
                "qwen3.attention.key_length": 128,
            },
            tensor_count=4,
        )

    cfg_p = tmp_path / "config.toml"
    cfg_p.write_text(f'[models]\ndirectories = ["{dir1}", "{dir2}"]\n', encoding="utf-8")
    cfg, _ = load_config(config_path=cfg_p, base_dir=tmp_path)
    cat = ModelCatalog(cfg)
    entries = cat.scan()

    labels = [e.label for e in entries]
    ids = [e.id for e in entries]
    assert len(labels) == len(set(labels)), f"Duplicate labels remained: {labels}"
    assert len(ids) == len(set(ids)), f"Duplicate ids remained: {ids}"
    assert "Coding" in labels
    assert any("Coding (" in l and "WhiteRabbitNeo" in l for l in labels)
    assert [c.label for c in cat.curated_entries] == ["Coding"]

    # Template-less qwen3-4b receives explicit ChatML Jinja fallback
    q3 = cat.get("qwen3-4b-abliterated-q4_k_m.gguf")
    assert q3 is not None
    assert q3.profile_key == "qwen3_4b"
    assert q3.has_chat_template is False
    assert "<|im_start|>" in q3.chat_template


def test_memory_admission_explains_moe_vs_dense_and_no_repack():
    # Gemma 4 26B A4B MoE with no_repack & cpu_moe fits hybrid cleanly (~7.3 GiB RAM < 11.5 GiB)
    meta_26b = GGUFMetadata(
        path=Path("/tmp/gemma-4-26B-A4B.gguf"),
        valid=True,
        architecture="gemma4",
        architecture_supported=True,
        block_count=30,
        embedding_length=2816,
        head_count_kv=8,
        key_length=256,
        expert_count=128,
        expert_used_count=8,
    )
    est_reject = estimate_memory(
        meta_26b,
        total_bytes=8_285_000_000,
        gpu_layers=20,
        cpu_moe=True,
        no_repack=False,
    )
    assert est_reject.fit_status == "exceeds_memory"
    assert "repack allowance" in est_reject.admission_reason
    assert "MoE (128 experts)" in est_reject.admission_reason

    est_admit = estimate_memory(
        meta_26b,
        total_bytes=8_285_000_000,
        gpu_layers=99,
        cpu_moe=True,
        no_repack=True,
    )
    assert est_admit.fit_status == "fits_hybrid"
    assert "no-repack" in est_admit.admission_reason

    # 8.16 GB dense Qwen3.8-27B admits cleanly with --no-repack -ngl 14
    meta_27b = GGUFMetadata(
        path=Path("/tmp/Qwen3.8-27B.gguf"),
        valid=True,
        architecture="qwen35",
        architecture_supported=True,
        block_count=65,
        embedding_length=5120,
        head_count_kv=4,
        key_length=256,
        expert_count=None,
    )
    est_27b = estimate_memory(
        meta_27b,
        total_bytes=8_766_000_000,
        gpu_layers=14,
        no_repack=True,
        kv_type_k="q8_0",
        kv_type_v="q8_0",
    )
    assert est_27b.fit_status == "fits_hybrid"
    assert "dense" in est_27b.admission_reason


def test_real_backend_provenance_ldd_doctor_and_health(tmp_path: Path):
    cfg, _ = load_config()
    rigel = RigelCppBackend(cfg)
    prov = rigel.provenance()
    assert prov["status"] == "verified"
    assert prov.get("ldd_ok") is True
    assert not prov.get("missing_shared_libs")
    assert prov.get("binary_version")

    # Doctor JSON exposes backend_provenance + proxy bypass distinction
    hub_root = Path(__file__).resolve().parents[1]
    cp = subprocess.run(
        ["python3", "-m", "scripts.doctor", "--json"]
        if False
        else [str(hub_root / ".venv/bin/python"), str(hub_root / "scripts/doctor.py"), "--json"],
        cwd=str(hub_root),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert cp.returncode == 0
    doc = json.loads(cp.stdout)
    assert doc["backend_provenance"]["status"] == "verified"
    assert doc["backend_provenance"]["ldd_ok"] is True
    assert "hub_runtime_bypass" in doc["proxy_env"]

    # /api/health reports backend_provenance cleanly
    (tmp_path / "config.toml").write_text('[models]\ndirectories = []\n', encoding="utf-8")
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path)
    client = TestClient(app)
    csrf = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"}).json()["csrf_token"]
    health = client.get("/api/health", headers={"X-CSRF-Token": csrf})
    assert health.status_code == 200
    body = health.json()
    assert body["inference"]["backend_provenance"]["status"] == "verified"
    assert body["inference"]["backend_provenance"]["ldd_ok"] is True
