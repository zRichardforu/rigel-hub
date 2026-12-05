"""Resource manager API routes: status, leases, backends, grace policy, and manual Work resume."""

from __future__ import annotations

import re
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.inference.resource_manager import BackendDescriptor, BackendKind, ResourceClass
from backend.security.ssrf import SSRFError, validate_public_url
from .deps import get_state, require_auth

router = APIRouter(prefix="/api/resources", tags=["resources"])


class RegisterBackendRequest(BaseModel):
    backend_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    label: str = Field(min_length=1, max_length=120)
    endpoint_url: str = Field(min_length=8, max_length=500)
    model_name: str = Field(default="", max_length=200)
    capabilities: list[str] = Field(default_factory=lambda: ["chat", "tools"])
    allow_private_lan: bool = False
    enabled: bool = True
    notes: str = Field(default="", max_length=400)


class ResourceConfigUpdateRequest(BaseModel):
    grace_period_s: float | None = Field(default=None, ge=0.0, le=300.0)
    work_yield_timeout_s: float | None = Field(default=None, ge=1.0, le=120.0)
    prefer_instant_for_chat_during_work: bool | None = None


@router.get("/status")
async def resource_status(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return state.resource_manager.get_status()


@router.get("/backends")
async def list_backends(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return {"backends": [b.to_dict() for b in state.resource_manager.list_backends()]}


@router.post("/backends")
async def register_openai_backend(
    body: RegisterBackendRequest,
    request: Request,
    session=Depends(require_auth),
):
    state = get_state(request)
    url = body.endpoint_url.strip()
    if not body.allow_private_lan:
        try:
            validate_public_url(url, resolve_dns=False)
        except (SSRFError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail=f"External endpoint blocked by URL policy ({exc}); enable allow_private_lan for explicit trusted LAN endpoints.",
            ) from exc
    elif not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(status_code=400, detail="Only http/https endpoint URLs are allowed.")

    try:
        desc = state.resource_manager.register_backend(
            BackendDescriptor(
                backend_id=body.backend_id,
                kind=BackendKind.OPENAI_COMPATIBLE,
                label=body.label,
                resource_class=ResourceClass.REMOTE_HTTP,
                capabilities=list(body.capabilities),
                endpoint_url=url,
                model_name=body.model_name,
                enabled=body.enabled,
                notes=body.notes,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.db.log_audit("resource_backend_registered", actor=session.get("username", ""), detail={"backend_id": desc.backend_id})
    return {"backend": desc.to_dict()}


@router.delete("/backends/{backend_id}")
async def delete_backend(backend_id: str, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    try:
        ok = state.resource_manager.remove_backend(backend_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Backend not found")
    state.db.log_audit("resource_backend_removed", actor=session.get("username", ""), detail={"backend_id": backend_id})
    return {"ok": True}


@router.put("/config")
async def update_resource_config(body: ResourceConfigUpdateRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    rcfg = state.cfg.resources
    if body.grace_period_s is not None:
        rcfg.grace_period_s = float(body.grace_period_s)
    if body.work_yield_timeout_s is not None:
        rcfg.work_yield_timeout_s = float(body.work_yield_timeout_s)
    if body.prefer_instant_for_chat_during_work is not None:
        rcfg.prefer_instant_for_chat_during_work = bool(body.prefer_instant_for_chat_during_work)
    state.db.log_audit("resource_config_updated", actor=session.get("username", ""), detail=rcfg.model_dump())
    return {"resources": rcfg.model_dump()}


@router.post("/resume-work")
async def resume_suspended_work(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    resumed = await state.resource_manager.resume_suspended_work()
    return {"resumed": resumed, "status": state.resource_manager.get_status()}
