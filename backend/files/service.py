"""Immutable verified file artifacts and bounded exports, without executing generated code."""
from __future__ import annotations

import hashlib
import io
import os
import secrets
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from backend.database.db import Database
from .formats import MAX_ARCHIVE_ENTRIES, MAX_EXPANDED_BYTES, extension, generate_file, safe_relative_name, validate_file


def register_file(db: Database, root: Path, cid: int, mid: int | None, name: str, raw: bytes) -> dict:
    mime = validate_file(raw, name)
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / (secrets.token_hex(16) + extension(name))
    digest = hashlib.sha256(raw).hexdigest()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        if path.stat().st_size != len(raw) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("File write verification failed")
        aid = db.add_artifact(conversation_id=cid, message_id=mid, tool_call_id=None, kind="file", filename=name,
                              mime_type=mime, width=None, height=None, byte_size=len(raw), sha256=digest, storage_path=str(path))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"id": aid, "kind": "file", "filename": name, "mime_type": mime, "byte_size": len(raw),
            "url": f"/api/artifacts/{aid}"}


def create_file(db: Database, root: Path, cid: int, mid: int | None, name: str, content: str) -> dict:
    raw, _ = generate_file(name, content)
    return register_file(db, root, cid, mid, name, raw)


def export_bytes(db: Database, root: Path, cid: int, ids: list[int], name: str = "files.zip") -> bytes:
    safe_relative_name(name)
    ext = extension(name)
    if ext not in {".zip", ".tar.gz"}:
        raise ValueError("Archive filename must end in .zip or .tar.gz")
    if not ids or len(ids) > MAX_ARCHIVE_ENTRIES or len(set(ids)) != len(ids):
        raise ValueError("Select between 1 and 64 distinct artifacts")
    root = root.resolve()
    entries = []
    total = 0
    names = set()
    for aid in ids:
        art = db.get_artifact(aid)
        if not art or art["conversation_id"] != cid:
            raise ValueError(f"Artifact {aid} is not in this conversation")
        path = Path(art["storage_path"]).resolve()
        if root not in path.parents or not path.is_file():
            raise ValueError(f"Artifact {aid} is missing from managed storage")
        size = path.stat().st_size
        total += size
        if total > MAX_EXPANDED_BYTES:
            raise ValueError("Export exceeds total byte limit")
        raw = path.read_bytes()
        if len(raw) != art["byte_size"] or hashlib.sha256(raw).hexdigest() != art["sha256"]:
            raise ValueError(f"Artifact {aid} content integrity check failed")
        filename = safe_relative_name(art["filename"])
        if filename in names:
            p = PurePosixPath(filename)
            filename = str(p.with_name(f"{p.stem}-{aid}{p.suffix}"))
        names.add(filename)
        entries.append((filename, raw))
    buf = io.BytesIO()
    if ext == ".zip":
        # Store already generated content without extreme compression ratios.
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
            for filename, raw in entries:
                archive.writestr(filename, raw)
    else:
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as archive:
            for filename, raw in entries:
                info = tarfile.TarInfo(filename)
                info.size = len(raw)
                info.mode = 0o600
                archive.addfile(info, io.BytesIO(raw))
    result = buf.getvalue()
    validate_file(result, name)
    return result
