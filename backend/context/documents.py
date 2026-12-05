"""Lightweight document, archive, and media metadata extraction + FTS5 chunk indexing."""

from __future__ import annotations

import io
import json
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pypdf import PdfReader

if TYPE_CHECKING:
    from backend.database.db import Database


def _extract_office_text(data: bytes, mime_type: str, max_chars: int) -> str | None:
    if mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        from docx import Document
        doc = Document(io.BytesIO(data))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())[:max_chars]
    if mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines: list[str] = []
        try:
            for sh in book:
                lines.append(f"[Sheet: {sh.title}]")
                for row in sh.iter_rows(values_only=True):
                    vals = [str(c) if c is not None else "" for c in row]
                    if any(vals):
                        lines.append(json.dumps(vals, ensure_ascii=False))
                    if sum(len(x) for x in lines) >= max_chars:
                        break
        finally:
            book.close()
        return "\n".join(lines)[:max_chars]
    if mime_type == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        from pptx import Presentation
        prs = Presentation(io.BytesIO(data))
        lines = []
        for idx, slide in enumerate(prs.slides, 1):
            stexts = [sh.text.strip() for sh in slide.shapes if getattr(sh, "has_text_frame", False) and sh.text.strip()]
            lines.append(f"[Slide {idx}]\n" + "\n".join(stexts))
        return "\n\n".join(lines)[:max_chars]
    if mime_type in (
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.spreadsheet",
    ):
        from odf import teletype
        from odf.opendocument import load as odf_load
        from odf.text import H, P
        odf_doc = odf_load(io.BytesIO(data))
        parts: list[str] = []
        for el in odf_doc.getElementsByType(H) + odf_doc.getElementsByType(P):
            t = teletype.extractText(el).strip()
            if t:
                parts.append(t)
        return "\n".join(parts)[:max_chars]
    return None


def _extract_archive_summary(data: bytes, mime_type: str, max_chars: int) -> tuple[str, dict[str, int]]:
    lines = ["Archive contents:"]
    snippets: list[str] = []
    file_count = 0
    if mime_type == "application/zip":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                file_count += 1
                lines.append(f"- {info.filename} ({info.file_size} bytes)")
                if info.file_size <= 64_000 and len(snippets) < 12:
                    raw_member = zf.read(info.filename)
                    if b"\x00" not in raw_member[:2048]:
                        try:
                            txt = raw_member.decode("utf-8").strip()
                            if txt:
                                snippets.append(f"--- {info.filename} ---\n{txt[:2500]}")
                        except UnicodeDecodeError:
                            pass
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                file_count += 1
                lines.append(f"- {member.name} ({member.size} bytes)")
                if member.size <= 64_000 and len(snippets) < 12:
                    fobj = tf.extractfile(member)
                    if fobj is not None:
                        raw_member = fobj.read(64_001)
                        if b"\x00" not in raw_member[:2048]:
                            try:
                                txt = raw_member.decode("utf-8").strip()
                                if txt:
                                    snippets.append(f"--- {member.name} ---\n{txt[:2500]}")
                            except UnicodeDecodeError:
                                pass
    full = "\n".join(lines + ([""] + snippets if snippets else []))[:max_chars]
    return full, {"total_pages": file_count, "extracted_pages": len(snippets), "archive_files": file_count}


def extract_document_text(
    data: bytes,
    mime_type: str,
    *,
    filename: str = "",
    max_pages: int = 20,
    max_chars: int = 80_000,
) -> tuple[str, dict[str, Any]]:
    """Extract text/metadata from PDF, Office/ODF, archives, UTF-8 text/code, or video."""
    if mime_type == "application/pdf":
        reader = PdfReader(io.BytesIO(data))
        total_pages = len(reader.pages)
        pages_to_read = min(total_pages, max_pages)
        parts: list[str] = []
        acc = 0
        for idx in range(pages_to_read):
            txt = (reader.pages[idx].extract_text() or "").strip()
            if txt:
                block = f"[Page {idx + 1}]\n{txt}"
                parts.append(block)
                acc += len(block)
                if acc >= max_chars:
                    break
        full = "\n\n".join(parts)[:max_chars]
        return full, {"total_pages": total_pages, "extracted_pages": pages_to_read}

    if mime_type in ("application/zip", "application/gzip"):
        return _extract_archive_summary(data, mime_type, max_chars)

    if mime_type.startswith("video/"):
        ffprobe = shutil.which("ffprobe")
        note = (
            f"Video attachment metadata: filename={filename or 'video'}, mime_type={mime_type}, "
            f"size_bytes={len(data)}, ffprobe_available={bool(ffprobe)}. "
            "Limitation: host lacks ffmpeg/ffprobe video frame decoding and active inference runtime does not decode video frame streams; only container metadata was inspected."
        )
        return note, {"total_pages": 0, "extracted_pages": 0, "ffmpeg_available": bool(ffprobe), "limitation": note}

    office_txt = _extract_office_text(data, mime_type, max_chars)
    if office_txt is not None:
        return office_txt, {"total_pages": 1, "extracted_pages": 1}

    text = data.decode("utf-8", errors="replace")[:max_chars]
    return text, {"total_pages": 1, "extracted_pages": 1}


def chunk_text(text: str, *, chunk_chars: int = 1200, overlap: int = 150) -> list[tuple[str, int]]:
    """Split text into overlapping chunks with approximate token counts."""
    clean = text.strip()
    if not clean:
        return []
    chunks: list[tuple[str, int]] = []
    start = 0
    n = len(clean)
    while start < n:
        end = min(n, start + chunk_chars)
        if end < n:
            nl = clean.rfind("\n", start + chunk_chars // 2, end)
            sp = clean.rfind(" ", start + chunk_chars // 2, end)
            split_at = max(nl, sp)
            if split_at > start:
                end = split_at
        piece = clean[start:end].strip()
        if piece:
            chunks.append((piece, max(1, len(piece) // 3)))
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


def ingest_document(
    db: Database,
    *,
    attachment_id: int,
    conversation_id: int,
    storage_path: Path,
    mime_type: str,
    filename: str = "",
    max_pages: int = 20,
) -> dict[str, Any]:
    """Extract document/archive/video text or metadata and populate FTS5 document_chunks."""
    data = storage_path.read_bytes()
    text, meta = extract_document_text(data, mime_type, filename=filename, max_pages=max_pages)
    chunks = chunk_text(text)
    with db.connect(write=True) as conn:
        conn.execute(
            "UPDATE attachments SET extracted_text=? WHERE id=?",
            (text[:32000], attachment_id),
        )
    db.add_document_chunks(attachment_id, conversation_id, chunks)
    meta["chunks"] = len(chunks)
    return meta
