"""Model catalog, profile editing, lifecycle control, and metrics endpoints."""

from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend.config.schema import ModelProfileConfig
from backend.inference.lifecycle import startup_profile_key
from backend.inference.resource_manager import ConsumerKind
from backend.inference.speculation import validate_speculation_profile
from backend.models.catalog import ModelCatalog
from .deps import get_state, require_auth

router = APIRouter(prefix="/api/models", tags=["models"])


class LoadModelRequest(BaseModel):
    model_id: str


@router.get("")
async def list_models(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return {
        "curated_models": [e.to_curated_dict() for e in state.catalog.curated_entries],
        "models": [e.to_dict() for e in state.catalog.entries],
        "projectors": [
            {
                "filename": p.path.name,
                "path": str(p.path),
                "name": p.name,
                "projector_type": p.clip_projector_type,
                "size_mb": round(p.path.stat().st_size / (1024**2), 1),
            }
            for p in state.catalog.projectors
        ],
        "auto_routing": state.cfg.models.auto_routing,
        "backend_capabilities": state.inference.capabilities().to_dict(),
        "status": state.inference.get_status(),
    }


@router.post("/rescan")
async def rescan_models(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    entries = state.catalog.scan(state.db.get_model_profiles())
    return {"count": len(entries), "models": [e.to_dict() for e in entries]}


@router.get("/status")
async def model_status(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    st = state.inference.get_status()
    rm_st = state.resource_manager.get_status()
    st["resource_lease"] = rm_st.get("lease")
    st["work_active"] = rm_st.get("work_active")
    return st


@router.post("/load")
async def load_model(body: LoadModelRequest, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    entry = state.catalog.get(body.model_id)
    if not entry:
        raise HTTPException(status_code=404, detail=f"Unknown model: {body.model_id}")
    try:
        await state.resource_manager.acquire_lease(ConsumerKind.CHAT, entry, owner_id="manual_load")
    except Exception as exc:
        if "cancelled" in str(exc).lower():
            status = state.inference.get_status()
            status["cancelled"] = True
            return status
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return state.inference.get_status()


@router.post("/cancel-load")
async def cancel_model_load(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    cancelled = state.inference.cancel_load()
    return {
        "cancelled": cancelled,
        "state": state.inference.state.value,
        "load_phase": state.inference.load_phase,
    }


@router.post("/unload")
async def unload_model(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    await state.resource_manager.force_unload()
    return state.inference.get_status()


@router.post("/cancel")
async def cancel_generation(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    cancelled = state.inference.cancel_generation()
    return {"cancelled": cancelled, "state": state.inference.state.value}


@router.put("/{model_id:path}/profile")
async def update_model_profile(
    model_id: str,
    profile: ModelProfileConfig,
    request: Request,
    _session=Depends(require_auth),
):
    state = get_state(request)
    entry = state.catalog.get(model_id)
    if not entry:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    if "extra_args" in profile.model_fields_set:
        raise HTTPException(status_code=422, detail="Arbitrary CLI arguments cannot be changed through the API")
    payload: dict[str, Any] = dict(state.db.get_model_profiles().get(entry.id) or {})
    payload.update(profile.model_dump(exclude_none=True, exclude_unset=True))
    staged_profiles = {**state.db.get_model_profiles(), entry.id: payload}
    staged = ModelCatalog(state.cfg, capabilities=state.inference.capabilities())
    staged.scan(staged_profiles)
    candidate = staged.get(entry.id)
    try:
        validate_speculation_profile(candidate, state.inference.capabilities())
        if state.inference.external_base_url and (candidate.effective_profile.get("speculation") or {}).get("mode", "off") != "off":
            raise ValueError("Startup-only MTP settings cannot be managed on an external inference server")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    state.db.save_model_profile(entry.id, payload)
    state.catalog.scan(state.db.get_model_profiles())
    updated = state.catalog.get(entry.id)
    active = state.inference.active_model
    reload_required = bool(active and active.id == entry.id and startup_profile_key(active) != startup_profile_key(updated))
    return {"ok": True, "model": updated.to_dict() if updated else None, "reload_required": reload_required,
            "reload_note": "Startup settings apply on the next load/turn, after the current turn releases its lock" if reload_required else ""}
