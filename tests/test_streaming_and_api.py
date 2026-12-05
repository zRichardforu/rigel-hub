"""End-to-end API tests with mock inference: streaming, research tools, vision checks, and model switching."""

from __future__ import annotations

import io
import json
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from PIL import Image

from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=(10, 180, 90)).save(buf, format="PNG")
    return buf.getvalue()


def test_end_to_end_chat_tools_vision_and_model_switch(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {"general.architecture": "gemma4", "general.name": "Gemma E4B", "general.file_type": 15},
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-mmproj-f16.gguf",
        {"general.architecture": "clip", "general.type": "mmproj", "general.name": "Gemma E4B", "general.file_type": 1},
    )
    write_synthetic_gguf(
        mdir / "llama3.2-1b-uncensored.gguf",
        {"general.architecture": "llama", "general.name": "Llama 3.2 1B", "general.file_type": 7},
    )

    (tmp_path / "config.toml").write_text(
        f'[auth]\nenabled = false\n[models]\ndirectories = ["{mdir}"]\n',
        encoding="utf-8",
    )

    mstate = MockInferenceState()
    # Turn 1: model issues native web_search call, then answers with citation
    mstate.next_chunks = [
        [
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_ws_1",
                        "function": {"name": "web_search", "arguments": '{"query": "rigel cpp"}'},
                    }
                ]
            }
        ],
        [
            {"reasoning": "Synthesizing from search hit."},
            {"content": "See [Rigel Docs](https://example.org/rigel)."},
        ],
    ]

    def searx_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.org/rigel",
                            "title": "Rigel Docs",
                            "content": "Out-of-core MoE inference.",
                        }
                    ]
                },
            )
        return httpx.Response(200, text="OK")

    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(
            config_path=tmp_path / "config.toml",
            base_dir=tmp_path,
            external_inference_url=inf_url,
            searx_transport=httpx.MockTransport(searx_handler),
            resolve_dns=False,
        )
        with TestClient(app) as client:
            cid = client.post("/api/conversations", json={"title": "Research"}).json()["conversation"]["id"]

            # Streaming web research turn (autonomous web search triggered by query)
            r_stream = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": "gemma4-e4b-Q4_K_M.gguf",
                    "text": "Search what Rigel.cpp does.",
                },
            )
            assert r_stream.status_code == 200
            events = [json.loads(line) for line in r_stream.text.splitlines() if line.strip()]
            assert any(e["type"] == "tool_result" and e["name"] == "web_search" for e in events)
            assert any(e["type"] == "done" and e["status"] == "completed" for e in events)

            details = client.get(f"/api/conversations/{cid}").json()
            assert len(details["messages"]) == 2
            assert len(details["sources"]) == 1
            assert details["messages"][1]["reasoning_content"] == "Synthesizing from search hit."

            # Upload image and verify text-only model rejects image input cleanly
            att_res = client.post(
                f"/api/conversations/{cid}/attachments",
                files={"file": ("sample.png", _make_png_bytes(), "image/png")},
            )
            assert att_res.status_code == 200
            att_id = att_res.json()["attachment"]["id"]

            r_bad_vis = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": "llama3.2-1b-uncensored.gguf",
                    "text": "What is in this image?",
                    "attachment_ids": [att_id],
                },
            )
            assert r_bad_vis.status_code == 400

            # Switch to text-only model for normal prompt without losing conversation history
            mstate.next_chunks = [[{"content": "Switched cleanly without losing history."}]]
            r_switch = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": "llama3.2-1b-uncensored.gguf",
                    "text": "Summarize our chat.",
                },
            )
            assert r_switch.status_code == 200
            details2 = client.get(f"/api/conversations/{cid}").json()
            assert len(details2["messages"]) == 4
    finally:
        srv.shutdown()
