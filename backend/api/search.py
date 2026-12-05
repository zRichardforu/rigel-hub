"""Dual SearXNG health and personal search history API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import get_state, require_auth

router = APIRouter(prefix="/api/search", tags=["search"])


class PersonalSearchLogRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    category: str = "general"
    language: str = "all"
    time_range: str = ""


class AgentSearchTestRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    category: str = "general"
    language: str = "all"
    time_range: str = ""


@router.get("/health")
async def search_health(
    request: Request,
    probe: bool = False,
    probe_dns: bool = False,
    _session=Depends(require_auth),
):
    state = get_state(request)
    health = await state.searx_client.check_health(probe_json=probe, probe_dns=probe_dns)
    return {
        "enabled": state.cfg.search.enabled,
        "personal_url": state.cfg.search.personal_url,
        "agent_url": state.cfg.search.agent_url,
        "instances": health,
    }


@router.get("/personal-history")
async def get_personal_history(request: Request, limit: int = 50, _session=Depends(require_auth)):
    state = get_state(request)
    return {"history": state.db.list_personal_search_history(limit=min(max(1, limit), 200))}


@router.post("/personal-history")
async def add_personal_history(
    body: PersonalSearchLogRequest, request: Request, _session=Depends(require_auth)
):
    state = get_state(request)
    state.db.add_personal_search(body.query, body.category, body.language, body.time_range)
    return {"ok": True}


@router.post("/query")
async def query_agent_search(
    body: AgentSearchTestRequest, request: Request, _session=Depends(require_auth)
):
    state = get_state(request)
    if not state.cfg.search.enabled:
        raise HTTPException(status_code=503, detail="Search is disabled in settings")
    try:
        resp = await state.searx_client.search(
            body.query,
            category=body.category,
            language=body.language,
            time_range=body.time_range,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    from backend.search.searxng_client import _parse_unresponsive_engines

    return {
        "query": resp.query,
        "cached": resp.cached,
        "latency_ms": resp.latency_ms,
        "unresponsive_engines": resp.unresponsive_engines,
        "unresponsive_engine_details": _parse_unresponsive_engines(resp.unresponsive_engines),
        "results": [r.to_dict() for r in resp.results],
    }
