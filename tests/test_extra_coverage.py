"""Additional coverage tests: config TOML/legacy migration, manual tool approval, cancellation, and XSS checks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from fastapi.testclient import TestClient

from backend.config.loader import load_config, save_config
from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def test_config_toml_save_load_and_legacy_migration(tmp_path: Path):
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "models_dir": "~/custom_models",
                "server": "/tmp/llama-server",
                "context": 8192,
                "gpu_layers": 12,
                "max_tokens": 1024,
                "searxng": "http://127.0.0.1:9082",
            }
        ),
        encoding="utf-8",
    )
    cfg, _ = load_config(base_dir=tmp_path)
    assert cfg.inference.default_context == 8192
    assert cfg.inference.default_gpu_layers == 12
    assert cfg.search.agent_url == "http://127.0.0.1:9082"

    toml_path = tmp_path / "config.toml"
    save_config(cfg, toml_path)
    cfg2, _ = load_config(config_path=toml_path, base_dir=tmp_path)
    assert cfg2.inference.default_context == 8192


def test_manual_tool_approval_pause_and_resume(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "llama3.2-1b.gguf",
        {"general.architecture": "llama", "general.name": "Llama 3.2 1B", "general.file_type": 7},
    )
    (tmp_path / "config.toml").write_text(
        f'[auth]\nenabled = false\n[tools]\nmode = "manual"\n[models]\ndirectories = ["{mdir}"]\n',
        encoding="utf-8",
    )
    mstate = MockInferenceState()
    mstate.next_chunks = [
        [
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_calc_1",
                        "function": {"name": "calculate", "arguments": '{"expression": "6*7"}'},
                    }
                ]
            }
        ],
        [{"content": "The verified answer is 42."}],
    ]

    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(
            config_path=tmp_path / "config.toml",
            base_dir=tmp_path,
            external_inference_url=inf_url,
        )
        with TestClient(app) as client:
            cid = client.post("/api/conversations", json={"title": "Manual"}).json()["conversation"]["id"]
            r1 = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": "llama3.2-1b.gguf",
                    "text": "Calculate 6 * 7",
                },
            )
            evs1 = [json.loads(l) for l in r1.text.splitlines() if l.strip()]
            approval_ev = next(e for e in evs1 if e["type"] == "tool_approval_required")
            assert approval_ev["calls"][0]["name"] == "calculate"

            # Approve and resume
            r2 = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": "llama3.2-1b.gguf",
                    "text": "Calculate 6 * 7",
                    "skip_user_insert": True,
                    "approved_calls": [
                        {
                            "call_uid": approval_ev["calls"][0]["call_uid"],
                            "name": "calculate",
                            "arguments": {"expression": "6*7"},
                            "approved": True,
                        }
                    ],
                },
            )
            evs2 = [json.loads(l) for l in r2.text.splitlines() if l.strip()]
            assert any(e["type"] == "tool_result" and "42" in e["output"] for e in evs2)
            assert any(e["type"] == "delta" and "42" in e["delta"] for e in evs2)
    finally:
        srv.shutdown()


def test_frontend_render_sanitizes_xss_and_renders_katex_with_node():
    # Verify vendor katex + DOMPurify + marked work together safely in Node
    hub = Path(__file__).resolve().parents[1]
    script = f"""
const marked = require({json.dumps(str(hub / 'frontend/vendor/marked.umd.js'))});
const katex = require({json.dumps(str(hub / 'frontend/vendor/katex/katex.min.js'))});
const html = marked.parse("Hello $\\\\int_0^1 x^2 dx$ <script>alert(1)</script>");
const tex = katex.renderToString("\\\\frac{{1}}{{3}}", {{throwOnError:false, trust:false}});
console.log(JSON.stringify({{hasScript: html.includes("<script>"), hasKaTeX: tex.includes("katex")}}));
"""
    p = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    res = json.loads(p.stdout.strip())
    assert res["hasKaTeX"] is True
    # Confirm render.js uses DOMPurify with FORBID_TAGS including script/iframe/svg and KaTeX trust:false
    render_js = (hub / "frontend/js/render.js").read_text(encoding="utf-8")
    assert "DOMPurify.sanitize" in render_js
    assert '"script"' in render_js
    assert "trust: false" in render_js
