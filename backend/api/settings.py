"""Application settings and user preferences endpoints."""

from __future__ import annotations

from typing import Any, Literal
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from backend.config.loader import save_config
from .deps import get_state, require_auth

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsUpdate(BaseModel):
    auto_routing: bool | None = None
    tools_mode: Literal["disabled", "manual", "auto"] | None = None
    max_tool_iterations: int | None = None
    search_enabled: bool | None = None
    personal_url: str | None = None
    agent_url: str | None = None
    default_context: int | None = None
    default_gpu_layers: int | None = None
    default_threads: int | None = None
    idle_unload_s: int | None = None
    enable_auto_summary: bool | None = None
    persistent_memory_enabled: bool | None = None
    default_research_depth: Literal["auto", "quick", "standard", "deep"] | None = None
    self_correction_retries: int | None = None
    vram_budget_mib: int | None = None
    ram_budget_mib: int | None = None
    model_directories: list[str] | None = None
    theme: str | None = None
    reasoning_visibility: Literal["collapsed", "expanded", "hidden"] | None = None


@router.get("")
async def get_settings(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return {
        "config": state.cfg.model_dump(),
        "preferences": state.db.get_preferences(),
        "config_path": str(state.config_path),
    }


@router.put("")
async def update_settings(
    body: SettingsUpdate, request: Request, session=Depends(require_auth)
):
    state = get_state(request)
    cfg = state.cfg
    if body.auto_routing is not None:
        cfg.models.auto_routing = body.auto_routing
    if body.tools_mode is not None:
        cfg.tools.mode = body.tools_mode
    if body.max_tool_iterations is not None:
        cfg.tools.max_iterations = max(1, min(20, body.max_tool_iterations))
    if body.search_enabled is not None:
        cfg.search.enabled = body.search_enabled
    if body.personal_url is not None:
        cfg.search.personal_url = body.personal_url
    if body.agent_url is not None:
        cfg.search.agent_url = body.agent_url
    if body.default_context is not None:
        cfg.inference.default_context = max(256, min(262144, body.default_context))
    if body.default_gpu_layers is not None:
        cfg.inference.default_gpu_layers = max(0, min(999, body.default_gpu_layers))
    if body.default_threads is not None:
        cfg.inference.default_threads = max(1, min(256, body.default_threads))
    if body.idle_unload_s is not None:
        cfg.inference.idle_unload_s = max(0, min(86400, body.idle_unload_s))
    if body.enable_auto_summary is not None:
        cfg.context.enable_auto_summary = body.enable_auto_summary
    if body.persistent_memory_enabled is not None:
        cfg.context.persistent_memory_enabled = body.persistent_memory_enabled
    if body.default_research_depth is not None:
        cfg.search.default_research_depth = body.default_research_depth
    if body.self_correction_retries is not None:
        cfg.tools.self_correction_retries = max(0, min(5, body.self_correction_retries))
    if body.vram_budget_mib is not None:
        cfg.inference.vram_budget_mib = max(0, min(524288, body.vram_budget_mib))
    if body.ram_budget_mib is not None:
        cfg.inference.ram_budget_mib = max(512, min(2097152, body.ram_budget_mib))
    if body.model_directories is not None:
        cfg.models.directories = [d.strip() for d in body.model_directories if d.strip()]
        state.catalog.scan(state.db.get_model_profiles())
    if body.theme is not None:
        state.db.set_preference("theme", body.theme)
    if body.reasoning_visibility is not None:
        state.db.set_preference("reasoning_visibility", body.reasoning_visibility)

    save_config(cfg, state.config_path)
    state.db.log_audit("settings_updated", actor=session.get("username", ""))
    return {"ok": True, "config": cfg.model_dump(), "preferences": state.db.get_preferences()}
