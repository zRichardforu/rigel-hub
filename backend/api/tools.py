"""Tool registry inspection, Python session reset, and audit log endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from .deps import get_state, require_auth

router = APIRouter(prefix="/api", tags=["tools"])


@router.get("/tools")
async def list_tools(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return {
        "mode": state.cfg.tools.mode,
        "max_iterations": state.cfg.tools.max_iterations,
        "sandbox_backend": state.sandbox.detect_backend()
        if state.cfg.tools.sandbox_backend == "auto"
        else state.cfg.tools.sandbox_backend,
        "tools": [
            {
                "name": t.name,
                "category": t.category,
                "description": t.description,
                "parameters": t.parameters,
                "timeout_s": t.timeout_s,
            }
            for t in state.tools.list_tools()
        ],
    }


@router.post("/tools/reset-session/{cid}")
async def reset_python_session(cid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    state.sandbox.reset_session(cid)
    state.db.log_audit("python_session_reset", detail={"conversation_id": cid})
    return {"ok": True}


@router.get("/audit")
async def list_audit_logs(request: Request, limit: int = 100, _session=Depends(require_auth)):
    state = get_state(request)
    return {"logs": state.db.list_audit_logs(limit=min(max(1, limit), 500))}
