"""Controlled serving of validated PNG artifacts and uploaded attachments."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from backend.context.documents import ingest_document
from backend.security.uploads import UploadValidationError, validate_and_store_upload
from .deps import get_state, require_auth

router = APIRouter(prefix="/api", tags=["artifacts"])


@router.post("/conversations/{cid}/attachments")
async def upload_attachment(
    cid: int,
    request: Request,
    file: UploadFile = File(...),
    _session=Depends(require_auth),
):
    state = get_state(request)
    if not state.db.get_conversation(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")

    raw = await file.read(state.cfg.server.max_upload_bytes + 1)
    try:
        stored = validate_and_store_upload(
            raw,
            file.filename or "upload",
            state.paths["uploads_dir"],
            max_bytes=state.cfg.server.max_upload_bytes,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    meta: dict[str, object] = {}
    if stored.kind == "image":
        meta = {"width": stored.width, "height": stored.height}
    elif stored.kind == "audio":
        meta = {
            "duration_s": stored.duration_s,
            "sample_rate": stored.sample_rate,
            "channels": stored.channels,
        }
    att_id = state.db.add_attachment(
        conversation_id=cid,
        message_id=None,
        kind=stored.kind,
        filename=stored.filename,
        mime_type=stored.mime_type,
        byte_size=stored.byte_size,
        sha256=stored.sha256,
        storage_path=str(stored.storage_path),
        meta=meta,
    )
    if stored.kind in ("document", "archive", "video"):
        doc_meta = ingest_document(
            state.db,
            attachment_id=att_id,
            conversation_id=cid,
            storage_path=stored.storage_path,
            mime_type=stored.mime_type,
            filename=stored.filename,
            max_pages=state.cfg.search.max_pdf_pages,
        )
        meta.update(doc_meta)
        with state.db.connect(write=True) as conn:
            import json
            conn.execute("UPDATE attachments SET meta_json=? WHERE id=?", (json.dumps(meta), att_id))

    return {
        "attachment": {
            "id": att_id,
            "kind": stored.kind,
            "filename": stored.filename,
            "mime_type": stored.mime_type,
            "byte_size": stored.byte_size,
            "meta": meta,
            "url": f"/api/attachments/{att_id}",
        }
    }


@router.get("/attachments/{aid}")
async def get_attachment(aid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    att = state.db.get_attachment(aid)
    if not att:
        raise HTTPException(status_code=404, detail="Attachment not found")
    import json
    meta = json.loads(att.get('meta_json') or '{}')
    if meta.get('library_reference'):
        ref = state.library.resolve(_session['username'], meta['library_reference'])
        mime=att['mime_type']
        image=mime in ('image/png','image/jpeg','image/webp','image/gif','image/bmp')
        return FileResponse(state.library.path(ref['blob']), media_type=mime if image else 'application/octet-stream', filename=att['filename'],content_disposition_type='inline' if image else 'attachment', headers={'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'; sandbox"})
    p = Path(att["storage_path"]).resolve()
    uploads_root = state.paths["uploads_dir"].resolve()
    if uploads_root not in p.parents or not p.is_file():
        raise HTTPException(status_code=404, detail="Attachment file missing")
    return FileResponse(
        p,
        media_type=att["mime_type"],
        filename=att["filename"],
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/artifacts/{aid}")
async def get_artifact(
    aid: int, request: Request, download: bool = False, _session=Depends(require_auth)
):
    state = get_state(request)
    art = state.db.get_artifact(aid)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    p = Path(art["storage_path"]).resolve()
    artifacts_root = state.paths["artifacts_dir"].resolve()
    if artifacts_root not in p.parents or not p.is_file():
        raise HTTPException(status_code=404, detail="Artifact file missing")
    safe_name = Path(str(art["filename"] or "artifact")).name.replace('"', "_")
    mime = str(art.get("mime_type") or "application/octet-stream")
    disp = "attachment" if download else "inline"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    }
    if mime == "image/svg+xml" or mime.startswith("text/") or mime in {"application/xml", "application/xhtml+xml"}:
        headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox"
        )
    return FileResponse(
        p,
        media_type=mime,
        filename=safe_name,
        content_disposition_type=disp,
        headers=headers,
    )


@router.get("/artifacts/{aid}/preview")
async def get_artifact_preview(aid: int, request: Request, _session=Depends(require_auth)):
    """Return structured metadata and safe bounded text/CSV/JSON preview for an artifact."""
    import csv
    import io
    import json

    state = get_state(request)
    art = state.db.get_artifact(aid)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    p = Path(art["storage_path"]).resolve()
    artifacts_root = state.paths["artifacts_dir"].resolve()
    if artifacts_root not in p.parents or not p.is_file():
        raise HTTPException(status_code=404, detail="Artifact file missing")

    mime = str(art.get("mime_type") or "")
    info: dict[str, object] = {
        "id": art["id"],
        "conversation_id": art["conversation_id"],
        "message_id": art["message_id"],
        "tool_call_id": art["tool_call_id"],
        "kind": art["kind"],
        "filename": art["filename"],
        "mime_type": mime,
        "width": art["width"],
        "height": art["height"],
        "byte_size": art["byte_size"],
        "created_at": art["created_at"],
        "url": f"/api/artifacts/{aid}",
        "download_url": f"/api/artifacts/{aid}?download=1",
    }
    if mime == "text/csv":
        text = p.read_text(encoding="utf-8", errors="replace")[:100_000]
        reader = list(csv.reader(io.StringIO(text)))
        info["headers"] = reader[0] if reader else []
        info["rows"] = reader[1:101] if len(reader) > 1 else []
        info["total_rows"] = max(0, len(reader) - 1)
        info["text"] = text[:16_000]
        info["truncated"] = len(text) >= 100_000 or len(reader) > 101
    elif mime.startswith("text/") or mime in {"application/json", "image/svg+xml"}:
        raw_text = p.read_text(encoding="utf-8", errors="replace")
        if mime == "application/json":
            try:
                raw_text = json.dumps(json.loads(raw_text), indent=2, ensure_ascii=False)
            except Exception:
                pass
        info["text"] = raw_text[:24_000]
        info["truncated"] = len(raw_text) > 24_000
    return info
