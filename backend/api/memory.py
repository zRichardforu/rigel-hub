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


class MemoryUpdateRequest(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    fact_key: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    enabled: bool | None = None


@router.get("")
async def list_memories(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return {
        "persistent_memory_enabled": state.cfg.context.persistent_memory_enabled,
        "memories": state.db.list_memories(),
    }


@router.post("")
async def create_memory(body: MemoryCreateRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    item = state.db.add_memory(
        body.content,
        fact_key=body.fact_key,
        category=body.category,
        enabled=body.enabled,
    )
    state.db.log_audit("memory_created", actor=session.get("username", ""), detail={"id": item["id"]})
    return {"memory": item}


@router.patch("/{memory_id}")
async def update_memory(
    memory_id: int, body: MemoryUpdateRequest, request: Request, session=Depends(require_auth)
):
    state = get_state(request)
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
    if not state.db.delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="Memory item not found")
    state.db.log_audit("memory_deleted", actor=session.get("username", ""), detail={"id": memory_id})
    return {"ok": True}
