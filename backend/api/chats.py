"""Conversation CRUD, search, editing/resending, export, backup, and restore endpoints."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from .deps import get_state, require_auth

router = APIRouter(prefix="/api", tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str = Field(default="New chat", max_length=120)
    system_prompt: str = Field(default="", max_length=8000)
    auto_summarize: bool = True
    model_id: str = ""
    reasoning_mode: Literal["instant", "auto", "thinking", "deep_thinking"] = "auto"


class UpdateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    system_prompt: str | None = Field(default=None, max_length=8000)
    auto_summarize: bool | None = None
    model_id: str | None = None
    reasoning_mode: Literal["instant", "auto", "thinking", "deep_thinking"] | None = None


class EditMessageRequest(BaseModel):
    message_id: int
    content: str = Field(min_length=1, max_length=40000)


@router.get("/conversations")
async def list_conversations(request: Request, q: str = "", _session=Depends(require_auth)):
    state = get_state(request)
    return {"conversations": state.db.list_conversations(search=q)}


@router.post("/conversations")
async def create_conversation(
    body: CreateConversationRequest, request: Request, _session=Depends(require_auth)
):
    state = get_state(request)
    conv = state.db.create_conversation(
        title=body.title,
        system_prompt=body.system_prompt,
        auto_summarize=body.auto_summarize,
        model_id=body.model_id,
        reasoning_mode=body.reasoning_mode,
    )
    return {"conversation": conv}


@router.get("/conversations/{cid}")
async def get_conversation(cid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    details = state.db.get_conversation_details(cid)
    if not details:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return details


@router.patch("/conversations/{cid}")
async def update_conversation(
    cid: int, body: UpdateConversationRequest, request: Request, _session=Depends(require_auth)
):
    state = get_state(request)
    updated = state.db.update_conversation(
        cid,
        title=body.title,
        system_prompt=body.system_prompt,
        auto_summarize=body.auto_summarize,
        model_id=body.model_id,
        reasoning_mode=body.reasoning_mode,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"conversation": updated}


@router.delete("/conversations/{cid}")
async def delete_conversation(cid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    deleted, stored_paths = state.db.delete_conversation_with_files(cid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    state.sandbox.delete_stored_files(
        stored_paths,
        extra_roots=[state.paths["uploads_dir"]],
    )
    state.sandbox.reset_session(cid)
    return {"ok": True}


@router.post("/conversations/{cid}/reset-context")
async def reset_context(cid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    if not state.db.get_conversation(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    state.db.clear_summaries(cid)
    state.sandbox.reset_session(cid)
    return {"ok": True}


@router.post("/conversations/{cid}/truncate-from")
async def truncate_from_message(
    cid: int, body: EditMessageRequest, request: Request, _session=Depends(require_auth)
):
    state = get_state(request)
    msg = state.db.get_message(body.message_id)
    if not msg or msg["conversation_id"] != cid:
        raise HTTPException(status_code=404, detail="Message not found in conversation")
    removed, orphaned_paths = state.db.delete_messages_from_with_files(cid, body.message_id)
    if orphaned_paths:
        state.sandbox.delete_stored_files(
            orphaned_paths,
            extra_roots=[state.paths["uploads_dir"]],
        )
    return {"ok": True, "removed": removed, "edited_text": body.content}


@router.post("/conversations/{cid}/edit-message")
async def edit_user_message(
    cid: int, body: EditMessageRequest, request: Request, _session=Depends(require_auth)
):
    """Update a user message in place (preserving attachments & order) and remove subsequent turns."""
    state = get_state(request)
    msg = state.db.get_message(body.message_id)
    if not msg or msg["conversation_id"] != cid:
        raise HTTPException(status_code=404, detail="Message not found in conversation")
    if msg["role"] != "user":
        raise HTTPException(status_code=400, detail="Only user messages can be edited")
    new_text = body.content.strip()
    if not new_text:
        raise HTTPException(status_code=400, detail="Edited message cannot be empty")
    removed, orphaned_paths = state.db.delete_messages_after(cid, body.message_id)
    if orphaned_paths:
        state.sandbox.delete_stored_files(
            orphaned_paths,
            extra_roots=[state.paths["uploads_dir"]],
        )
    tok = await state.context_manager.count_tokens(new_text, state.inference.client)
    state.db.update_message(body.message_id, content=new_text, token_count=tok, status="completed")
    return {"ok": True, "message_id": body.message_id, "removed_after": removed, "edited_text": new_text}


@router.get("/conversations/{cid}/export")
async def export_conversation(
    cid: int,
    request: Request,
    format: Literal["json", "markdown"] = "markdown",
    _session=Depends(require_auth),
):
    state = get_state(request)
    if format == "json":
        txt = state.db.export_conversation_json(cid)
        if txt is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return Response(
            content=txt,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="conversation_{cid}.json"'},
        )
    md = state.db.export_conversation_markdown(cid)
    if md is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return PlainTextResponse(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="conversation_{cid}.md"'},
    )


@router.get("/database/backup")
async def download_backup(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        state.db.backup_to(tmp_path)
        data = tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)
    return Response(
        content=data,
        media_type="application/x-sqlite3",
        headers={"Content-Disposition": 'attachment; filename="rigel_hub_backup.sqlite3"'},
    )


@router.post("/database/restore")
async def restore_backup(
    request: Request, file: UploadFile = File(...), _session=Depends(require_auth)
):
    state = get_state(request)
    data = await file.read()
    if len(data) < 100 or not data.startswith(b"SQLite format 3\x00"):
        raise HTTPException(status_code=400, detail="Invalid SQLite backup file")
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        tmp_path = Path(tf.name)
        tmp_path.write_bytes(data)
    try:
        version = state.db.restore_from(tmp_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    state.db.log_audit("database_restored", detail={"schema_version": version})
    return {"ok": True, "schema_version": version}
