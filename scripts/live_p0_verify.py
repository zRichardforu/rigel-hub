"""Live end-to-end inference verification using real llama-server and real GGUF models."""

from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.main import create_app


def _make_test_image() -> bytes:
    im = Image.new("RGB", (128, 128), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([24, 24, 104, 104], fill=(220, 40, 40))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _parse_ndjson(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _collect_text(events: list[dict]) -> str:
    buf = ""
    for e in events:
        if e.get("type") == "replace_text":
            buf = e.get("content", "")
        elif e.get("type") == "delta":
            buf += e.get("delta", "")
    return buf


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        (tmp / "config.toml").write_text(
            '[auth]\nenabled = false\n'
            '[inference]\nbinary_path = "/home/richard/Desktop/rigelcpp/rigel.cpp/build-vulkan/bin/llama-server"\n'
            '[models]\ndirectories = ["/home/richard/Desktop/New Folder", "/home/richard/Downloads"]\n',
            encoding="utf-8",
        )
        app = create_app(config_path=tmp / "config.toml", base_dir=tmp)
        with TestClient(app) as client:
            cid = client.post("/api/conversations", json={"title": "P0 Live"}).json()["conversation"]["id"]

            # 1. Instant (Llama 3.2 1B): greeting, multi-turn, autonomous math & plot
            for prompt in [
                "Hello!",
                "What did I just say?",
                "Calculate the determinant of [[2, 1], [1, 3]]",
                "Plot the derivative of sin(x)",
            ]:
                r = client.post(
                    "/api/chat/stream",
                    json={"conversation_id": cid, "model_id": "llama3.2-1b-uncensored.gguf", "text": prompt},
                )
                assert r.status_code == 200, r.text
                evs = _parse_ndjson(r.text)
                text = "".join(e.get("delta", "") for e in evs if e.get("type") == "delta")
                tools = [e for e in evs if e.get("type") == "tool_result"]
                arts = [a for e in evs if e.get("type") == "done" for a in (e.get("artifacts") or [])]
                done = next((e for e in evs if e.get("type") == "done"), {})
                print(f"[Instant] prompt={prompt!r} -> status={done.get('status')} tools={[t['name'] for t in tools]} arts={len(arts)} text={text[:140]!r}")
                assert "<|im_end|>" not in text and "<|im_start|>" not in text
                assert done.get("status") == "completed"

            # 2. Think Mini (VibeThinker 3B): reasoning tag separation
            cid2 = client.post("/api/conversations", json={"title": "Think Mini"}).json()["conversation"]["id"]
            r_tm = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid2, "model_id": "VibeThinker-3B-heretic-Q8_0.gguf", "text": "What is 15 * 12?"},
            )
            evs_tm = _parse_ndjson(r_tm.text)
            tm_reason = "".join(e.get("delta", "") for e in evs_tm if e.get("type") == "reasoning")
            tm_text = _collect_text(evs_tm)
            print(f"[Think Mini] reasoning_len={len(tm_reason)} text={tm_text[:140]!r}")
            assert tm_text.strip(), "Think Mini returned empty visible answer"
            assert "<think>" not in tm_text and "</think>" not in tm_text and "<ensure>" not in tm_text and "<json>" not in tm_text

            # 3. Everyday (Gemma 4 E4B) + vision image upload (auto model switch!)
            cid3 = client.post("/api/conversations", json={"title": "Everyday Vision"}).json()["conversation"]["id"]
            att = client.post(
                f"/api/conversations/{cid3}/attachments",
                files={"file": ("red_square.png", _make_test_image(), "image/png")},
            ).json()["attachment"]
            r_vis = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid3,
                    "model_id": "gemma4-e4b-Q4_K_M.gguf",
                    "text": "What color is the square in this image? Reply briefly.",
                    "attachment_ids": [att["id"]],
                },
            )
            evs_vis = _parse_ndjson(r_vis.text)
            vis_text = "".join(e.get("delta", "") for e in evs_vis if e.get("type") == "delta")
            vis_reason = "".join(e.get("delta", "") for e in evs_vis if e.get("type") == "reasoning")
            vis_done = next((e for e in evs_vis if e.get("type") == "done"), {})
            print(f"[Everyday Vision] status={vis_done.get('status')} reasoning_len={len(vis_reason)} text={vis_text[:160]!r}")
            assert vis_done.get("status") == "completed"

            # 4. Coding (Qwen 2.5 Coder 7B): auto switch + code output
            cid4 = client.post("/api/conversations", json={"title": "Coding"}).json()["conversation"]["id"]
            r_code = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid4,
                    "model_id": "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
                    "text": "Write a 3-line Python function to reverse a string.",
                },
            )
            evs_code = _parse_ndjson(r_code.text)
            code_text = "".join(e.get("delta", "") for e in evs_code if e.get("type") == "delta")
            code_done = next((e for e in evs_code if e.get("type") == "done"), {})
            print(f"[Coding] status={code_done.get('status')} text={code_text[:160]!r}")
            assert code_done.get("status") == "completed"

            # Verify no messages remain stuck as 'streaming'
            for check_cid in (cid, cid2, cid3, cid4):
                msgs = client.get(f"/api/conversations/{check_cid}").json()["messages"]
                assert all(m["status"] != "streaming" for m in msgs)

    print("ALL LIVE P0/P3/P4 INFERENCE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
