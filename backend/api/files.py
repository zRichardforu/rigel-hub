"""Versioned file creation and export API backed by the verified artifact registry."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from backend.files.formats import available_formats
from backend.files.service import create_file, export_bytes, register_file
from .deps import get_state, require_auth

router = APIRouter(prefix="/api/v1", tags=["files"])


class FileRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=240)
    content: str = Field(max_length=512000)
    message_id: int | None = None


class ExportRequest(BaseModel):
    artifact_ids: list[int] = Field(min_length=1, max_length=64)
    filename: str = "files.zip"


@router.get("/files/capabilities")
async def capabilities(_session=Depends(require_auth)):
    return available_formats()


def check_conversation(state, cid, mid=None):
    if not state.db.get_conversation(cid):
        raise HTTPException(404, "Conversation not found")
    if mid is not None:
        message = state.db.get_message(mid)
        if not message or message["conversation_id"] != cid or message["role"] != "assistant":
            raise HTTPException(400, "File must belong to an assistant message in this conversation")


@router.post("/conversations/{cid}/files")
async def create(cid: int, body: FileRequest, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    check_conversation(state, cid, body.message_id)
    try:
        art = create_file(state.db, state.paths["artifacts_dir"], cid, body.message_id, body.filename, body.content)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"artifact": art, "verified": True}


@router.post("/conversations/{cid}/exports")
async def export(cid: int, body: ExportRequest, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    check_conversation(state, cid)
    try:
        raw = export_bytes(state.db, state.paths["artifacts_dir"], cid, body.artifact_ids, body.filename)
        art = register_file(state.db, state.paths["artifacts_dir"], cid, None, body.filename, raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"artifact": art, "verified": True}
