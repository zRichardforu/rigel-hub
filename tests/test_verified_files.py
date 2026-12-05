"""Actual generated contents, archive boundaries, registry association and reload tests."""
from __future__ import annotations

import base64
import io
import json
import stat
import zipfile
from pathlib import Path

import httpx
import pytest

from backend.config.schema import ToolsConfig
from backend.database.db import Database
from backend.files.formats import available_formats, generate_file, safe_relative_name, validate_file
from backend.files.service import create_file, export_bytes
from backend.main import create_app
from backend.tools.file_tools import register_file_tools
from backend.tools.intent import route_intent_and_tier
from backend.tools.math_tools import _persist_artifacts
from backend.tools.registry import ToolContext, ToolRegistry
from backend.tools.sandbox import SandboxExecutor, SandboxResult


@pytest.mark.parametrize("name,content", [
    ("note.txt", "Привет, Rigel\n"), ("README.md", "# Test\n"), ("app.log", "ok\n"),
    ("src/main.c", '#include "main.h"\nint main(void) { return 0; }\n'), ("src/main.h", "#pragma once\n"),
    ("main.cpp", "int main() { return 0; }\n"), ("types.hpp", "#pragma once\n"), ("hello.py", "print('hello')\n"),
    ("app.js", "export const value = 1;\n"), ("app.ts", "const value: number = 1;\n"),
    ("index.html", "<h1>Test</h1>"), ("app.css", "body { color: red; }"), ("data.json", '{"ok":true}'),
    ("config.yaml", "enabled: true\n"), ("config.toml", "enabled = true\n"), ("settings.ini", "[settings]\nok=true\n"),
    ("data.xml", "<data>ok</data>"), ("run.sh", "#!/bin/sh\necho ok\n"), ("query.sql", "SELECT 1;"),
    ("data.csv", "x,y\n1,2\n"), ("data.tsv", "x\ty\n1\t2\n")])
def test_real_text_generation_contents(name, content):
    raw, mime = generate_file(name, content)
    assert raw.decode("utf-8") == content
    assert mime == validate_file(raw, name)


@pytest.mark.parametrize("name", ["../escape.txt", "/etc/passwd", "a/../b.txt", "a\\b.txt", "a//b.txt", "a\x00.txt", "C:escape.txt"])
def test_unsafe_names_rejected(name):
    with pytest.raises(ValueError):
        safe_relative_name(name)


@pytest.mark.parametrize("name,raw", [("bad.json", b"{bad}"), ("bad.json", b"NaN"), ("bad.xml", b'<!DOCTYPE x [<!ENTITY p "bad">]><x/>'), ("bad.xml", b"<broken>"), ("bad.zip", b"not an archive"), ("a.py", b"x\0y")])
def test_corrupt_text_formats_rejected(name, raw):
    with pytest.raises(ValueError):
        validate_file(raw, name)


def test_real_export_integrity_ownership_and_tamper_detection(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    cid = db.create_conversation()["id"]
    other = db.create_conversation()["id"]
    root = tmp_path / "artifacts"
    first = create_file(db, root, cid, None, "src/main.cpp", "int main() { return 0; }\n")
    second = create_file(db, root, cid, None, "src/types.hpp", "#pragma once\n")
    raw = export_bytes(db, root, cid, [first["id"], second["id"]])
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.namelist() == ["src/main.cpp", "src/types.hpp"]
        assert archive.read("src/types.hpp") == b"#pragma once\n"
    with pytest.raises(ValueError, match="not in this conversation"):
        export_bytes(db, root, other, [first["id"]])
    record = db.get_artifact(first["id"])
    Path(record["storage_path"]).write_text("modified")
    with pytest.raises(ValueError, match="integrity"):
        export_bytes(db, root, cid, [first["id"]])


def test_archive_rejects_traversal_links_and_bombs():
    for mode in ("traversal", "symlink", "bomb"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            if mode == "traversal":
                archive.writestr("../escape.txt", "test")
            elif mode == "symlink":
                info = zipfile.ZipInfo("link")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "/etc/passwd")
            else:
                archive.writestr("huge.txt", b"0" * 1_000_000)
        with pytest.raises(ValueError):
            validate_file(buf.getvalue(), "bad.zip")


def test_optional_documents_never_return_fake_files():
    for ext, info in available_formats()["documents"].items():
        if not info["available"]:
            with pytest.raises(ValueError, match="requires optional"):
                generate_file("report" + ext, "text")


def test_separate_figure_request_produces_independent_tool_calls():
    routing = route_intent_and_tier("Generate two separate figures, one showing y=x² and another showing y=x³.",
                                    tools_enabled=True, search_enabled=False, supports_native=True)
    assert [(name, args["expression"]) for name, args in routing.deterministic_calls] == [("plot_function", "x**2"), ("plot_function", "x**3")]


def test_three_actual_pngs_validate_and_remain_independent_after_reload(tmp_path):
    from PIL import Image
    db = Database(tmp_path / "hub.sqlite")
    cid = db.create_conversation()["id"]
    mid = db.add_message(conversation_id=cid, role="assistant", content="Files", model_id="test")
    sb = SandboxExecutor(ToolsConfig(), artifacts_dir=tmp_path / "arts", sessions_dir=tmp_path / "sessions")
    payload = []
    for idx, color in enumerate(("red", "green", "blue")):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), color).save(buf, format="PNG")
        payload.append({"filename": f"pic{idx+1}.png", "data_b64": base64.b64encode(buf.getvalue()).decode()})
    arts = sb._validate_and_save_artifacts(payload)
    ctx = ToolContext(conversation_id=cid, message_id=mid, db=db)
    _persist_artifacts(SandboxResult(ok=True, backend_used="trusted-test", stdout="", stderr="", artifacts=arts), ctx)
    details = Database(tmp_path / "hub.sqlite").get_conversation_details(cid)
    assert len(details["artifacts"]) == 3
    assert {a["message_id"] for a in details["artifacts"]} == {mid}
    for art in details["artifacts"]:
        record = db.get_artifact(art["id"])
        with Image.open(record["storage_path"]) as image:
            assert image.size == (20, 20)


@pytest.mark.asyncio
async def test_real_file_tools_link_execution_and_persist(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    cid = db.create_conversation()["id"]
    mid = db.add_message(conversation_id=cid, role="assistant", content="Files", model_id="test")
    ctx = ToolContext(conversation_id=cid, message_id=mid, db=db)
    registry = ToolRegistry()
    register_file_tools(registry, tmp_path / "artifacts")
    call_id, result = await registry.execute("create_file", {"filename": "hello.py", "content": "print(42)\n"}, ctx)
    assert not result.is_error
    record = db.get_artifact(result.artifacts[0]["id"])
    assert record["tool_call_id"] == call_id and record["message_id"] == mid
    assert Path(record["storage_path"]).read_text() == "print(42)\n"


@pytest.mark.asyncio
async def test_file_api_round_trip_actual_download_and_errors(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[auth]\nenabled=false\n[models]\ndirectories=[]\n')
    app = create_app(config_path=cfg, base_dir=tmp_path)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub") as client:
        assert (await client.get("/")).status_code == 200
        cid = (await client.post("/api/conversations", json={"title": "Files"})).json()["conversation"]["id"]
        response = await client.post(f"/api/v1/conversations/{cid}/files", json={"filename": "пример.txt", "content": "Привет\n"})
        assert response.status_code == 200, response.text
        art = response.json()["artifact"]
        download = await client.get(art["url"] + "?download=1")
        assert download.status_code == 200 and download.content.decode() == "Привет\n"
        assert "filename*=utf-8" in download.headers["content-disposition"]
        exported = await client.post(f"/api/v1/conversations/{cid}/exports", json={"artifact_ids": [art["id"]]})
        assert exported.status_code == 200, exported.text
        zipped = await client.get(exported.json()["artifact"]["url"])
        with zipfile.ZipFile(io.BytesIO(zipped.content)) as archive:
            assert archive.read("пример.txt").decode() == "Привет\n"
        invalid = await client.post(f"/api/v1/conversations/{cid}/files", json={"filename": "../bad.txt", "content": "bad"})
        assert invalid.status_code == 422
