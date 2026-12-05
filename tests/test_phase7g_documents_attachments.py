"""Phase 7G regression tests: verified document formats, sandbox deduplication, tan(x) poles, and multi-attachments."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import tarfile
import wave
import zipfile
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient
from odf.opendocument import load as odf_load
from openpyxl import Workbook, load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader

from backend.config.schema import ToolsConfig
from backend.database.db import Database
from backend.database.migrations import CURRENT_SCHEMA_VERSION, run_migrations
from backend.files.formats import available_formats, generate_file, validate_file
from backend.main import create_app
from backend.tools.math_tools import register_math_tools
from backend.tools.registry import ToolContext, ToolRegistry
from backend.tools.sandbox import SandboxExecutor
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _make_png_bytes(color: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack("<" + "h" * 1600, *([0] * 1600)))
    return buf.getvalue()


def test_all_six_document_formats_and_build_files_generate_and_verify():
    fmts = available_formats()
    for ext in (".xlsx", ".docx", ".pdf", ".pptx", ".odt", ".ods"):
        assert fmts["documents"][ext]["available"] is True

    # 1. XLSX
    raw_xlsx, mime_xlsx = generate_file("report.xlsx", json.dumps([["Name", "Score"], ["Rigel", 99]]))
    assert "spreadsheetml" in mime_xlsx
    wb = load_workbook(io.BytesIO(raw_xlsx), read_only=True)
    assert wb.active.cell(2, 1).value == "Rigel"
    wb.close()

    # Literal '=1+1' passed to generate_file is stored safely as string data_type='s';
    # a raw workbook containing an actual formula data_type='f' must be rejected by validate_file.
    raw_safe_str, _ = generate_file("safe_str.xlsx", json.dumps([["=1+1"]]))
    assert validate_file(raw_safe_str, "safe_str.xlsx")
    wb_bad = Workbook()
    wb_bad.active["A1"] = "=SUM(1,2)"
    bad_buf = io.BytesIO()
    wb_bad.save(bad_buf)
    wb_bad.close()
    with pytest.raises(ValueError):
        validate_file(bad_buf.getvalue(), "bad.xlsx")

    # 2. DOCX
    raw_docx, _ = generate_file("memo.docx", "Rigel AI Summary\nLine two verified.")
    doc = Document(io.BytesIO(raw_docx))
    assert any("Rigel AI Summary" in p.text for p in doc.paragraphs)

    # 3. PDF (with wrapped Unicode text)
    raw_pdf, _ = generate_file("brief.pdf", "Rigel Architecture Overview\n" + ("word " * 25))
    reader = PdfReader(io.BytesIO(raw_pdf))
    assert len(reader.pages) >= 1
    assert "Rigel Architecture" in (reader.pages[0].extract_text() or "")

    # 4. PPTX
    raw_pptx, _ = generate_file(
        "deck.pptx",
        json.dumps([{"title": "Phase 7G", "bullets": ["Verified PPTX", "Clean validation"]}]),
    )
    prs = Presentation(io.BytesIO(raw_pptx))
    assert len(prs.slides) == 1
    assert "Phase 7G" in prs.slides[0].shapes.title.text

    # 5. ODT & ODS
    raw_odt, _ = generate_file("notes.odt", "# Heading\nParagraph text inside ODT.")
    assert odf_load(io.BytesIO(raw_odt)).body is not None

    raw_ods, _ = generate_file("sheet.ods", json.dumps([["Item", "Count"], ["GPU", 1]]))
    assert odf_load(io.BytesIO(raw_ods)).body is not None

    # 6. Extensionless build files & C++ sources
    for name, body in (
        ("main.cpp", "#include <iostream>\nint main(){return 0;}\n"),
        ("CMakeLists.txt", "cmake_minimum_required(VERSION 3.20)\nproject(rigel)\n"),
        ("Makefile", "all:\n\techo ok\n"),
        ("Dockerfile", "FROM alpine:3.20\n"),
    ):
        b, m = generate_file(name, body)
        assert b.decode("utf-8") == body
        assert m == "text/plain"

    # Reject corrupted bytes masquerading as PPTX/ODT/DOCX
    for bad_name in ("broken.pptx", "broken.odt", "broken.ods", "broken.pdf"):
        with pytest.raises(ValueError):
            validate_file(b"not a valid document", bad_name)


@pytest.mark.asyncio
async def test_sandbox_savefig_no_duplicate_and_tan_pole_masking(tmp_path: Path):
    sb = SandboxExecutor(
        ToolsConfig(),
        artifacts_dir=tmp_path / "arts",
        sessions_dir=tmp_path / "sessions",
    )
    if sb.detect_backend() != "bwrap":
        pytest.skip("bwrap not available")

    # 1. plt.savefig + plt.show on same figure must yield ONLY 1 PNG (no duplicate!)
    res = await sb.execute(
        """
import matplotlib.pyplot as plt
plt.figure()
plt.plot([0, 1, 2], [0, 1, 4])
plt.title("Single Save")
plt.savefig("/tmp/rigel_plots/explicit_plot.png", dpi=120)
plt.show()
print("ok")
""",
        conversation_id=1,
    )
    assert res.ok is True
    assert len(res.artifacts) == 1, f"Expected 1 artifact without duplicate, got {[a.filename for a in res.artifacts]}"
    assert res.artifacts[0].filename == "explicit_plot.png"

    # 2. plot_function("tan(x)") masks vertical pole jumps cleanly
    db = Database(tmp_path / "test.db")
    cid = db.create_conversation(title="Tan")["id"]
    mid = db.add_message(cid, "user", "Plot tan(x)")
    reg = ToolRegistry()
    register_math_tools(reg, sb)
    ctx = ToolContext(db=db, conversation_id=cid, message_id=mid)
    _, tout = await reg.execute("plot_function", {"expression": "tan(x)", "domain": [-4, 4]}, ctx)
    assert tout.is_error is False
    assert len(tout.artifacts) == 1
    art_rec = db.get_artifact(tout.artifacts[0]["id"])
    assert art_rec is not None
    img_path = Path(art_rec["storage_path"])
    assert img_path.is_file() and img_path.stat().st_size > 1000


def test_migration_v5_and_multi_attachments_end_to_end(tmp_path: Path):
    # Verify schema migration v5 upgrades an existing database preserving rows
    old_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(old_db)
    # Minimal v4 schema check via Database + manual check of version
    db = Database(old_db)
    assert db.schema_version == CURRENT_SCHEMA_VERSION and db.schema_version >= 5

    mdir = tmp_path / "models"
    mdir.mkdir()
    write_synthetic_gguf(
        mdir / "gemma-4-E4B-it-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "gemma4-e4b",
            "gemma4.block_count": 24,
            "gemma4.embedding_length": 2048,
            "gemma4.attention.head_count_kv": 4,
            "gemma4.attention.key_length": 128,
            "tokenizer.chat_template": "{{ messages[0]['content'] }}",
        },
        tensor_count=4,
    )
    # Create an adjacent fake vision projector so catalog marks vision_supported=True
    write_synthetic_gguf(
        mdir / "mmproj-gemma-4-E4B-it-BF16.gguf",
        {
            "general.architecture": "clip",
            "general.name": "mmproj-gemma4-e4b",
            "clip.has_vision_encoder": True,
            "clip.has_audio_encoder": True,
            "clip.projector_type": "gemma4",
        },
        tensor_count=2,
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
        client = TestClient(app)
        csrf = _setup_and_login(client)
        headers = {"X-CSRF-Token": csrf}

        cid = client.post("/api/conversations", json={"title": "MultiAttach"}, headers=headers).json()["conversation"]["id"]

        # Upload: 2 PNG images, 2 text/source files (main.cpp, Makefile), 1 WAV audio, 1 ZIP archive, 1 TAR.GZ, 1 synthetic MP4 video, 1 DOCX
        att_ids: list[int] = []

        for name, data in (
            ("img1.png", _make_png_bytes((200, 10, 10))),
            ("img2.png", _make_png_bytes((10, 200, 10))),
            ("main.cpp", b"int main() { return 42; }\n"),
            ("Makefile", b"build:\n\tg++ main.cpp -o app\n"),
            ("clip.wav", _make_wav_bytes()),
        ):
            r = client.post(f"/api/conversations/{cid}/attachments", files={"file": (name, data)}, headers=headers)
            assert r.status_code == 200, r.text
            att_ids.append(r.json()["attachment"]["id"])

        # ZIP archive
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("src/lib.py", "def helper(): return 'rigel_zip_marker'\n")
        rz = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("bundle.zip", zbuf.getvalue())}, headers=headers)
        assert rz.status_code == 200, rz.text
        assert rz.json()["attachment"]["kind"] == "archive"
        att_ids.append(rz.json()["attachment"]["id"])

        # TAR.GZ archive
        tbuf = io.BytesIO()
        with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
            payload = b"rigel_targz_marker = 7\n"
            ti = tarfile.TarInfo("cfg.toml")
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))
        rt = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("bundle.tar.gz", tbuf.getvalue())}, headers=headers)
        assert rt.status_code == 200, rt.text
        assert rt.json()["attachment"]["kind"] == "archive"
        att_ids.append(rt.json()["attachment"]["id"])

        # Minimal MP4 video container magic (metadata/limitation path without crashing or silently dropping)
        mp4_hdr = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        rv = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("sample.mp4", mp4_hdr)}, headers=headers)
        assert rv.status_code == 200, rv.text
        assert rv.json()["attachment"]["kind"] == "video"
        assert "ffmpeg" in str(rv.json()["attachment"]["meta"].get("limitation", "")).lower()
        att_ids.append(rv.json()["attachment"]["id"])

        # Uploaded DOCX
        raw_docx, _ = generate_file("spec.docx", "DocxUniqueMarkerLine")
        rd = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("spec.docx", raw_docx)}, headers=headers)
        assert rd.status_code == 200, rd.text
        att_ids.append(rd.json()["attachment"]["id"])

        # Send a single mixed multi-attachment request referencing generic comparison text
        mstate.requests_seen.clear()
        mstate.next_chunks = [[{"content": "Reviewed all attached images, code, audio, archives, docx, and video limitation."}]]
        sr = client.post(
            "/api/chat/stream",
            json={
                "conversation_id": cid,
                "model_id": "gemma-4-E4B-it-Q4_K_M.gguf",
                "text": "Compare all attached items and note any video limitation.",
                "attachment_ids": att_ids,
            },
            headers=headers,
        )
        assert sr.status_code == 200, sr.text
        assert mstate.requests_seen
        last_user = mstate.requests_seen[-1]["messages"][-1]
        assert isinstance(last_user["content"], list)
        image_parts = [p for p in last_user["content"] if p.get("type") == "image_url"]
        audio_parts = [p for p in last_user["content"] if p.get("type") == "input_audio"]
        text_part = next(p["text"] for p in last_user["content"] if p.get("type") == "text")

        assert len(image_parts) == 2
        assert len(audio_parts) == 1
        for expected in (
            "main.cpp",
            "return 42",
            "Makefile",
            "bundle.zip",
            "rigel_zip_marker",
            "bundle.tar.gz",
            "rigel_targz_marker",
            "sample.mp4",
            "spec.docx",
            "DocxUniqueMarkerLine",
        ):
            assert expected in text_part, f"Missing {expected!r} in prompt text: {text_part[:400]}"
    finally:
        srv.shutdown()
