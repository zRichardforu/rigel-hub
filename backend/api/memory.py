"""Explicit CRUD routes for user-controlled persistent contextual memory."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import get_state, require_auth

router = APIRouter(prefix="/api/memories", tags=["memories"])


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    fact_key: str = Field(default="", max_length=80)
    category: str = Field(default="general", max_length=40)
    enabled: bool = True
    source_conversation: int | None = None


class MemoryUpdateRequest(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    fact_key: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    enabled: bool | None = None


@router.get("")
async def list_memories(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owner=_session['username']
    with state.db.connect() as c:
        control=c.execute('SELECT enabled FROM memory_controls WHERE owner=?',(owner,)).fetchone()
        rows=c.execute("SELECT * FROM persistent_memories WHERE owner=? OR (owner='' AND ?) ORDER BY updated_at DESC",(owner,owner==state.cfg.auth.username)).fetchall()
    return {"persistent_memory_enabled":state.cfg.context.persistent_memory_enabled and (not control or bool(control[0])),"memories":[dict(r) for r in rows]}


@router.post("")
async def create_memory(body: MemoryCreateRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    if body.source_conversation is not None and (session['username']!=state.cfg.auth.username or not state.db.get_conversation(body.source_conversation)):
        raise HTTPException(404,'Conversation not found')
    item = state.db.add_memory(
        body.content,
        fact_key=body.fact_key,
        category=body.category,
        enabled=body.enabled,
        owner=session["username"],
        source_conversation=body.source_conversation,
    )
    state.db.log_audit("memory_created", actor=session.get("username", ""), detail={"id": item["id"]})
    return {"memory": item}


@router.patch("/{memory_id}")
async def update_memory(
    memory_id: int, body: MemoryUpdateRequest, request: Request, session=Depends(require_auth)
):
    state = get_state(request)
    check_owner(state,session,memory_id)
    updated = state.db.update_memory(
        memory_id,
        content=body.content,
        fact_key=body.fact_key,
        category=body.category,
        enabled=body.enabled,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Memory item not found")
    state.db.log_audit("memory_updated", actor=session.get("username", ""), detail={"id": memory_id})
    return {"memory": updated}


@router.delete("/{memory_id}")
async def delete_memory(memory_id: int, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    check_owner(state,session,memory_id)
    if not state.db.delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="Memory item not found")
    state.db.log_audit("memory_deleted", actor=session.get("username", ""), detail={"id": memory_id})
    return {"ok": True}


def check_owner(state,session,memory_id):
    with state.db.connect() as c:
        row=c.execute("SELECT id FROM persistent_memories WHERE id=? AND (owner=? OR (owner='' AND ?))",(memory_id,session['username'],session['username']==state.cfg.auth.username)).fetchone()
    if not row:raise HTTPException(404,'Memory item not found')

class Control(BaseModel):
    enabled:bool

@router.put('/control/global')
async def control(body:Control,request:Request,session=Depends(require_auth)):
    with get_state(request).db.connect(write=True) as c:
        c.execute('INSERT OR REPLACE INTO memory_controls VALUES(?,?)',(session['username'],int(body.enabled)))
    return {'enabled':body.enabled}
