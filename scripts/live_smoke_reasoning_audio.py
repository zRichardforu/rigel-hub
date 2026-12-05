#!/usr/bin/env python3
"""Targeted live smoke verification for reasoning modes, capabilities, and native audio input.

Runs against the real Rigel Hub FastAPI backend and real `llama-server` binary
using local GGUF checkpoints without running a full benchmark matrix.
"""

from __future__ import annotations

import io
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from fastapi.testclient import TestClient

HUB_ROOT = Path(__file__).resolve().parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.main import create_app


def _make_chord_wav(path: Path) -> bytes:
    """Create a 1.5s 16 kHz mono WAV containing three distinct pitched tones (C4 -> E4 -> G4)."""
    sr = 16000
    notes = [(261.63, 0.5), (329.63, 0.5), (392.00, 0.5)]
    frames = bytearray()
    for freq, dur in notes:
        n = int(sr * dur)
        for i in range(n):
            env = min(1.0, i / 400.0, (n - i) / 400.0)
            s = env * (0.65 * math.sin(2 * math.pi * freq * i / sr) + 0.25 * math.sin(4 * math.pi * freq * i / sr))
            frames.extend(struct.pack("<h", int(14000 * s)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


def _parse_ndjson_events(resp_text: str) -> list[dict]:
    events = []
    for line in resp_text.splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def main() -> int:
    report: dict = {"curated_capabilities": {}, "gemma4": {}, "vibethinker": {}}
    with tempfile.TemporaryDirectory(prefix="rigel_live_smoke_") as td:
        td_path = Path(td)
        cfg_copy = td_path / "config.toml"
        src_cfg = (HUB_ROOT / "config.toml").read_text(encoding="utf-8")
        # Force tools off for direct inference reasoning & audio smoke accuracy unless needed
        cfg_copy.write_text(src_cfg, encoding="utf-8")

        app = create_app(config_path=cfg_copy, base_dir=td_path)
        with TestClient(app) as client:
            reg = client.post("/api/auth/setup", json={"username": "rigel", "password": "live-smoke-password"})
            if reg.status_code != 200:
                print(f"Auth setup failed: {reg.text}", file=sys.stderr)
                return 1
            headers = {"X-CSRF-Token": reg.json()["csrf_token"]}

            models = client.get("/api/models").json()["curated_models"]
            for m in models:
                report["curated_capabilities"][m["profile_key"]] = {
                    "id": m["id"],
                    "label": m["label"],
                    "capabilities": m["capabilities"],
                    "audio_supported": m["audio_supported"],
                    "reasoning_capabilities": m["reasoning_capabilities"],
                }

            gemma = next((m for m in models if m["profile_key"] == "gemma4_e4b"), None)
            if not gemma:
                print("gemma4_e4b not found!", file=sys.stderr)
                return 1

            # Ensure tools are disabled for crisp measurement of pure inference latency & reasoning tokens
            client.put("/api/settings", json={"tools_mode": "disabled"}, headers=headers)

            conv = client.post("/api/conversations", json={"title": "Live Smoke"}, headers=headers).json()["conversation"]
            cid = conv["id"]

            # 1) Load Gemma 4 and inspect /props
            load_res = client.post("/api/models/load", json={"model_id": gemma["id"]}, headers=headers)
            report["gemma4"]["load_status"] = load_res.status_code
            status_json = client.get("/api/models/status").json()
            report["gemma4"]["props"] = status_json.get("props")
            report["gemma4"]["live_reasoning_caps"] = status_json.get("reasoning_capabilities")

            def _run_turn(prompt: str, mode: str, att_ids: list[str] | None = None) -> dict:
                r = client.post(
                    "/api/chat/stream",
                    json={
                        "conversation_id": cid,
                        "model_id": gemma["id"],
                        "text": prompt,
                        "attachment_ids": att_ids or [],
                        "reasoning_mode": mode,
                    },
                    headers=headers,
                )
                evs = _parse_ndjson_events(r.text)
                done_ev = next((e for e in evs if e.get("type") == "done"), {})
                err_ev = next((e for e in evs if e.get("type") == "error"), None)
                metrics_ev = next((e for e in evs if e.get("type") == "metrics"), {})
                det = client.get(f"/api/conversations/{cid}").json()
                last_msg = det["messages"][-1]
                return {
                    "http_status": r.status_code,
                    "error": err_ev,
                    "content": last_msg.get("content", ""),
                    "reasoning_content": last_msg.get("reasoning_content", ""),
                    "reasoning_duration_ms": last_msg.get("reasoning_duration_ms"),
                    "reasoning_tokens": last_msg.get("reasoning_tokens"),
                    "metrics": metrics_ev,
                    "done_orchestration": done_ev.get("orchestration", {}).get("reasoning_control"),
                }

            # Clear between isolated checks or test sequentially cleanly
            report["gemma4"]["instant_greeting"] = _run_turn(
                "Say hello in one friendly sentence.", "instant"
            )
            conv2 = client.post("/api/conversations", json={"title": "Auto vs Think"}, headers=headers).json()["conversation"]
            cid = conv2["id"]
            report["gemma4"]["auto_greeting"] = _run_turn(
                "Say hello in one friendly sentence.", "auto"
            )

            conv3 = client.post("/api/conversations", json={"title": "Thinking Math"}, headers=headers).json()["conversation"]
            cid = conv3["id"]
            report["gemma4"]["thinking_problem"] = _run_turn(
                "A train travels 90 km in 1.5 hours. What is its average speed in meters per second? Show concise steps.",
                "thinking",
            )

            # 2) Audio test: upload WAV (+ test GStreamer OGG upload transcode)
            conv4 = client.post("/api/conversations", json={"title": "Audio Smoke"}, headers=headers).json()["conversation"]
            cid = conv4["id"]
            wav_path = td_path / "tones.wav"
            wav_bytes = _make_chord_wav(wav_path)
            up_wav = client.post(
                f"/api/conversations/{cid}/attachments",
                files={"file": ("tones.wav", wav_bytes, "audio/wav")},
                headers=headers,
            )
            att_wav = up_wav.json()["attachment"]
            report["gemma4"]["audio_wav_upload"] = att_wav

            if shutil.which("gst-launch-1.0"):
                ogg_path = td_path / "tones.ogg"
                proc = subprocess.run(
                    [
                        "gst-launch-1.0",
                        "-q",
                        "filesrc",
                        f"location={wav_path}",
                        "!",
                        "wavparse",
                        "!",
                        "audioconvert",
                        "!",
                        "opusenc",
                        "!",
                        "oggmux",
                        "!",
                        "filesink",
                        f"location={ogg_path}",
                    ],
                    stderr=subprocess.PIPE,
                    timeout=10.0,
                )
                if proc.returncode == 0 and ogg_path.is_file():
                    up_ogg = client.post(
                        f"/api/conversations/{cid}/attachments",
                        files={"file": ("tones.ogg", ogg_path.read_bytes(), "audio/ogg")},
                        headers=headers,
                    )
                    report["gemma4"]["audio_ogg_upload"] = up_ogg.json().get("attachment")

            report["gemma4"]["audio_inference"] = _run_turn(
                "Describe concisely what you hear in the attached audio clip.",
                "instant",
                att_ids=[att_wav["id"]],
            )

            # 3) Targeted VibeThinker-3B check (always emits <think>)
            vibe = next((m for m in models if m["profile_key"] == "vibethinker_3b"), None)
            if vibe:
                conv5 = client.post("/api/conversations", json={"title": "VibeThinker"}, headers=headers).json()["conversation"]
                r_vibe = client.post(
                    "/api/chat/stream",
                    json={
                        "conversation_id": conv5["id"],
                        "model_id": vibe["id"],
                        "text": "What is 17 * 23? Answer briefly.",
                        "reasoning_mode": "auto",
                    },
                    headers=headers,
                )
                evs_v = _parse_ndjson_events(r_vibe.text)
                det_v = client.get(f"/api/conversations/{conv5['id']}").json()
                last_v = det_v["messages"][-1]
                report["vibethinker"] = {
                    "http_status": r_vibe.status_code,
                    "content": last_v.get("content", ""),
                    "reasoning_content": last_v.get("reasoning_content", ""),
                    "reasoning_tokens": last_v.get("reasoning_tokens"),
                    "reasoning_duration_ms": last_v.get("reasoning_duration_ms"),
                    "metrics": next((e for e in evs_v if e.get("type") == "metrics"), {}),
                }

            client.post("/api/models/unload", json={}, headers=headers)

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
