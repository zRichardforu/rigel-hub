"""Automated tests for unified reasoning controls, capabilities, legacy sanitization, and audio input."""

from __future__ import annotations

import io
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.audio.media import detect_audio_mime, prepare_audio_for_storage
from backend.config.schema import AppConfig
from backend.context.manager import ContextManager
from backend.context.sanitizer import classify_legacy_message
from backend.inference.reasoning import ReasoningStreamParser, separate_reasoning_text
from backend.main import create_app
from backend.models.catalog import ModelCatalog
from backend.models.gguf_meta import inspect_gguf
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _make_wav_bytes(duration_s: float = 0.5, sample_rate: int = 16000, freq: float = 440.0) -> bytes:
    buf = io.BytesIO()
    nframes = int(duration_s * sample_rate)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        frames = bytearray()
        for i in range(nframes):
            val = int(12000 * math.sin(2 * math.pi * freq * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        w.writeframes(bytes(frames))
    return buf.getvalue()


def test_reasoning_stream_parser_chunk_splits_and_code_fences():
    samples = [
        ("<|channel>thought\nFirst step.\nSecond step.\n<channel|>Final answer.", "gemma4_channel", "First step.\nSecond step.\n", "Final answer."),
        ("<think>Plan A.\nPlan B.</think>\nResult is 42.", "think_tags", "Plan A.\nPlan B.", "Result is 42."),
        ("<thought>Hmm.</thought>\nYes.", "thought_tags", "Hmm.", "Yes."),
    ]
    for raw, expected_fmt, exp_r, exp_c in samples:
        # Feed 2 chars at a time to stress delimiter splitting across chunks
        parser = ReasoningStreamParser()
        got_r, got_c = [], []
        for idx in range(0, len(raw), 2):
            dr, dc = parser.feed(raw[idx : idx + 2])
            got_r.append(dr)
            got_c.append(dc)
        fr, fc = parser.flush()
        got_r.append(fr)
        got_c.append(fc)
        assert parser.detected_format == expected_fmt
        assert "".join(got_r).strip() == exp_r.strip()
        assert "".join(got_c).strip() == exp_c.strip()

    # Code blocks containing literal <think> tags must stay in content, never become reasoning
    fenced = "Example tag:\n```xml\n<think>not reasoning</think>\n```\nDone."
    parser = ReasoningStreamParser()
    r_parts, c_parts = [], []
    for idx in range(0, len(fenced), 3):
        dr, dc = parser.feed(fenced[idx : idx + 3])
        r_parts.append(dr)
        c_parts.append(dc)
    fr, fc = parser.flush()
    assert "".join(r_parts) + fr == ""
    assert "<think>not reasoning</think>" in "".join(c_parts) + fc


def test_gguf_long_template_and_model_reasoning_audio_capabilities(tmp_path: Path):
    # >4096 byte chat_template (matching gemma4-e4b ~11.9KB template length) must not be truncated
    long_template = "{{ 'padding' }}" * 350 + "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}"
    assert len(long_template) > 5000
    gemma_path = tmp_path / "gemma4-e4b-Q4_K_M.gguf"
    write_synthetic_gguf(
        gemma_path,
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma 4 E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": long_template,
        },
    )
    meta = inspect_gguf(gemma_path)
    assert len(meta.chat_template) == len(long_template)

    write_synthetic_gguf(
        tmp_path / "gemma4-e4b-mmproj-f16.gguf",
        {
            "general.architecture": "clip",
            "general.type": "mmproj",
            "general.name": "Gemma 4 E4B",
            "general.file_type": 1,
            "clip.has_vision_encoder": True,
            "clip.has_audio_encoder": True,
            "clip.audio.projector_type": "gemma4a",
        },
    )
    write_synthetic_gguf(
        tmp_path / "Qwen3-14B-abliterated.i1-IQ1_S.gguf",
        {
            "general.architecture": "qwen3",
            "general.name": "Qwen3 14B",
            "general.size_label": "14B",
            "general.file_type": 20,
            "tokenizer.chat_template": "{% if enable_thinking is defined and not enable_thinking %}<think>\n\n</think>{% endif %}",
        },
    )
    write_synthetic_gguf(
        tmp_path / "VibeThinker-3B-heretic-Q8_0.gguf",
        {
            "general.architecture": "qwen2",
            "general.name": "VibeThinker 3B",
            "general.size_label": "3B",
            "general.file_type": 7,
            "tokenizer.chat_template": "<think>",
        },
    )
    write_synthetic_gguf(
        tmp_path / "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
        {
            "general.architecture": "qwen2",
            "general.name": "Qwen2.5 Coder 7B",
            "general.size_label": "7B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{{ messages }}",
        },
    )

    cfg = AppConfig()
    cfg.models.directories = [str(tmp_path)]
    cat = ModelCatalog(cfg)
    cat.scan()
    by_prof = {m.profile_key: m for m in cat.curated_entries}

    gemma = by_prof["gemma4_e4b"]
    assert gemma.vision_supported is True
    assert gemma.audio_supported is True
    assert gemma.audio_projector_type == "gemma4a"
    g_rc = gemma.reasoning_capabilities()
    assert g_rc["supported_modes"] == ["instant", "auto", "thinking", "deep_thinking"]
    assert g_rc["can_disable_reasoning"] is True

    q3 = by_prof["qwen3_14b"]
    assert q3.audio_supported is False
    assert q3.reasoning_capabilities()["supported_modes"] == ["instant", "auto", "thinking", "deep_thinking"]

    vibe = by_prof["vibethinker_3b"]
    v_rc = vibe.reasoning_capabilities()
    assert "instant" not in v_rc["supported_modes"]
    assert v_rc["can_disable_reasoning"] is False
    assert "always" in v_rc["unsupported_reasons"]["instant"].lower()

    coder = by_prof["qwen25_coder_7b"]
    c_rc = coder.reasoning_capabilities()
    assert c_rc["supported_modes"] == ["instant", "auto"]
    assert "thinking" in c_rc["unsupported_reasons"]


def test_legacy_malformed_sanitizer_and_context_exclusion():
    bad_loop = (
        "high<|im_end|>\n"
        "<|im_start|>system\nhigh<|im_end|>\n"
        "<|im_start|>bot\nlow<|im_end|>\n"
        "<|im_start|>user\nrepeat"
    )
    assert classify_legacy_message({"role": "assistant", "content": bad_loop})["is_malformed"] is True
    assert classify_legacy_message({"role": "user", "content": bad_loop})["is_malformed"] is False
    assert classify_legacy_message({"role": "assistant", "content": "GGG" * 15})["is_malformed"] is True
    assert (
        classify_legacy_message(
            {"role": "assistant", "content": "ChatML example:\n```text\n<|im_start|>user\nhi<|im_end|>\n```"}
        )["is_malformed"]
        is False
    )

    # Non-destructive separation for stored legacy unsplit tags
    r, c = separate_reasoning_text("<think>internal trace</think>\nClean answer.")
    assert r == "internal trace" and c == "Clean answer."


def test_audio_validation_gstreamer_transcode_and_duration_bounds(tmp_path: Path):
    wav_bytes = _make_wav_bytes(0.4)
    assert detect_audio_mime(wav_bytes, "clip.wav") == "audio/wav"
    info_wav = prepare_audio_for_storage(wav_bytes, "clip.wav")
    assert info_wav.mime_type == "audio/wav"
    assert info_wav.sample_rate == 16000
    assert abs((info_wav.duration_s or 0) - 0.4) < 0.05

    with pytest.raises(ValueError, match="duration"):
        prepare_audio_for_storage(_make_wav_bytes(2.0), "too_long.wav", max_duration_s=1.0)

    with pytest.raises(ValueError, match="Unsupported"):
        prepare_audio_for_storage(b"\x7fELFnot_audio", "evil.wav")

    # Test real OGG container transcoding when gst-launch-1.0 is present
    if shutil.which("gst-launch-1.0"):
        in_wav = tmp_path / "src.wav"
        out_ogg = tmp_path / "voice.ogg"
        in_wav.write_bytes(wav_bytes)
        proc = subprocess.run(
            [
                "gst-launch-1.0",
                "-q",
                "filesrc",
                f"location={in_wav}",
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
                f"location={out_ogg}",
            ],
            stderr=subprocess.PIPE,
            timeout=10.0,
        )
        if proc.returncode == 0 and out_ogg.is_file():
            ogg_bytes = out_ogg.read_bytes()
            assert detect_audio_mime(ogg_bytes, "voice.ogg") == "audio/ogg"
            norm = prepare_audio_for_storage(ogg_bytes, "voice.ogg")
            assert norm.mime_type == "audio/wav"
            assert norm.transcoded_from == "audio/ogg"
            assert norm.sample_rate == 16000
            assert norm.channels == 1


def test_api_reasoning_modes_visibility_audio_upload_and_legacy_db_context(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma 4 E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-mmproj-f16.gguf",
        {
            "general.architecture": "clip",
            "general.type": "mmproj",
            "general.name": "Gemma 4 E4B",
            "general.file_type": 1,
            "clip.has_vision_encoder": True,
            "clip.has_audio_encoder": True,
            "clip.audio.projector_type": "gemma4a",
        },
    )
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
        {
            "general.architecture": "qwen2",
            "general.name": "Qwen2.5 Coder 7B",
            "general.size_label": "7B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{{ messages }}",
        },
    )

    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    mstate.audio = True
    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url, resolve_dns=False)
        with TestClient(app) as client:
            st = client.get("/api/auth/setup", params={})  # method check ignored; use POST below
            assert st.status_code in (404, 405)
            reg = client.post("/api/auth/setup", json={"username": "rigel", "password": "testpassword123"})
            assert reg.status_code == 200
            headers = {"X-CSRF-Token": reg.json()["csrf_token"]}

            models_resp = client.get("/api/models").json()
            by_prof = {m["profile_key"]: m for m in models_resp["curated_models"]}
            gemma_id = by_prof["gemma4_e4b"]["id"]
            coder_id = by_prof["qwen25_coder_7b"]["id"]

            conv = client.post("/api/conversations", json={"title": "Reasoning & Audio"}, headers=headers).json()["conversation"]
            cid = conv["id"]

            # Seed a legacy malformed assistant turn + unsplit <think> assistant turn directly into DB
            db = app.state.hub.db
            db.add_message(cid, "user", "First question", status="completed")
            db.add_message(
                cid,
                "assistant",
                "high<|im_end|>\n<|im_start|>system\nhigh<|im_end|>\n<|im_start|>bot\nlow",
                model_id=coder_id,
                status="completed",
            )
            db.add_message(
                cid,
                "assistant",
                "<think>Legacy hidden thought.</think>\nClean visible answer.",
                model_id=gemma_id,
                status="completed",
            )

            det = client.get(f"/api/conversations/{cid}").json()
            assert det["messages"][1]["is_malformed"] is True
            assert det["messages"][2]["is_malformed"] is False
            assert det["messages"][2]["reasoning_content"] == "Legacy hidden thought."
            assert det["messages"][2]["content"] == "Clean visible answer."

            # Hide reasoning presentation globally: must NOT disable reasoning capture or erase stored reasoning
            upd = client.put("/api/settings", json={"reasoning_visibility": "hidden"}, headers=headers)
            assert upd.status_code == 200
            assert client.get("/api/settings").json()["preferences"]["reasoning_visibility"] == "hidden"

            # 1) Reasoning mode = instant
            mstate.next_chunks = [[{"content": "Instant reply."}]]
            r_inst = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": gemma_id, "text": "Hello", "reasoning_mode": "instant"},
                headers=headers,
            )
            assert r_inst.status_code == 200
            req_inst = mstate.requests_seen[-1]
            assert req_inst["chat_template_kwargs"]["enable_thinking"] is False
            assert req_inst["max_tokens"] <= 512
            # Malformed legacy assistant message must have been excluded from outgoing context
            assert not any("<|im_start|>bot" in str(m.get("content", "")) for m in req_inst["messages"])

            # 2) Reasoning mode = deep_thinking with chunk-split Gemma4 channel tags
            mstate.next_chunks = [
                [
                    {"content": "<|ch"},
                    {"content": "annel>thought\nDeep step 1.\n<ch"},
                    {"content": "annel|>Answer 42."},
                ]
            ]
            r_deep = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": gemma_id, "text": "Analyze step by step", "reasoning_mode": "deep_thinking"},
                headers=headers,
            )
            assert r_deep.status_code == 200
            req_deep = mstate.requests_seen[-1]
            assert req_deep["chat_template_kwargs"]["enable_thinking"] is True
            assert req_deep["reasoning_budget_tokens"] >= 1024

            det_after = client.get(f"/api/conversations/{cid}").json()
            assert det_after["conversation"]["reasoning_mode"] == "deep_thinking"
            last_msg = det_after["messages"][-1]
            assert last_msg["content"] == "Answer 42."
            assert "Deep step 1." in last_msg["reasoning_content"]
            assert (last_msg["reasoning_tokens"] or 0) > 0

            # 3) Audio upload + optional-text submission to Gemma 4, rejection on Coder
            wav = _make_wav_bytes(0.5)
            up = client.post(
                f"/api/conversations/{cid}/attachments",
                files={"file": ("voice.wav", wav, "audio/wav")},
                headers=headers,
            )
            assert up.status_code == 200
            att_id = up.json()["attachment"]["id"]
            assert up.json()["attachment"]["kind"] == "audio"

            bad_model = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": coder_id, "text": "", "attachment_ids": [att_id]},
                headers=headers,
            )
            assert bad_model.status_code == 400

            mstate.next_chunks = [[{"content": "I heard a 440 Hz tone."}]]
            ok_audio = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": gemma_id, "text": "", "attachment_ids": [att_id]},
                headers=headers,
            )
            assert ok_audio.status_code == 200
            last_req = mstate.requests_seen[-1]
            last_user = [m for m in last_req["messages"] if m["role"] == "user"][-1]
            assert isinstance(last_user["content"], list)
            audio_parts = [p for p in last_user["content"] if p.get("type") == "input_audio"]
            assert len(audio_parts) == 1
            assert audio_parts[0]["input_audio"]["format"] == "wav"
            assert ContextManager is not None
    finally:
        srv.shutdown()
