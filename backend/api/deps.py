"""Shared application state and security dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from backend.config.schema import AppConfig
from backend.context.manager import ContextManager
from backend.database.db import Database
from backend.inference.lifecycle import InferenceManager
from backend.inference.resource_manager import GlobalResourceManager
from backend.models.catalog import ModelCatalog
from backend.search.searxng_client import SearXNGClient
from backend.security.auth import AuthManager, RateLimiter
from backend.tools.registry import ToolRegistry
from backend.tools.sandbox import SandboxExecutor
from backend.work.container import PodmanWorkRuntime
from backend.work.store import WorkStore
from backend.work.worker import WorkJobManager


@dataclass
class AppState:
    """Container holding initialized backend subsystems."""

    cfg: AppConfig
    config_path: Path
    paths: dict[str, Path]
    db: Database
    auth: AuthManager
    login_limiter: RateLimiter
    api_limiter: RateLimiter
    catalog: ModelCatalog
    inference: InferenceManager
    context_manager: ContextManager
    searx_client: SearXNGClient
    sandbox: SandboxExecutor
    tools: ToolRegistry
    resource_manager: GlobalResourceManager
    work_store: WorkStore
    work_manager: WorkJobManager
    work_runtime: PodmanWorkRuntime
    library: Any = None
    library_previews: Any = None
    retrieval: Any = None
    notebook_service: Any = None


def get_state(request: Request) -> AppState:
    return request.app.state.hub


def client_ip(request: Request) -> str:
    if request.app.state.hub.cfg.server.trust_proxy_headers:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _verify_origin(request: Request, cfg: AppConfig) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    expected = str(request.base_url).rstrip("/")
    allowed = {expected} | {o.rstrip("/") for o in cfg.server.cors_origins}
    if origin.rstrip("/") not in allowed:
        raise HTTPException(status_code=403, detail="Invalid request origin")


def require_auth(request: Request) -> dict[str, Any]:
    """Authenticate cookie session and enforce CSRF token on state-changing methods."""
    state = get_state(request)
    allowed, retry = state.api_limiter.check(client_ip(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="API rate limit exceeded",
            headers={"Retry-After": str(retry)},
        )

    if not state.cfg.auth.enabled:
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            _verify_origin(request, state.cfg)
        return {"username": state.cfg.auth.username, "csrf_token": ""}

    raw_cookie = request.cookies.get(AuthManager.COOKIE_NAME)
    if not raw_cookie:
        raise HTTPException(status_code=401, detail="Authentication required")
    valid, token_hash = state.auth.verify_token_signature(raw_cookie)
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    session = state.db.get_session(token_hash)
    if not session:
        raise HTTPException(status_code=401, detail="Session revoked or expired")

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        _verify_origin(request, state.cfg)
        csrf_hdr = request.headers.get("x-csrf-token", "")
        if not csrf_hdr or csrf_hdr != session["csrf_token"]:
            raise HTTPException(status_code=403, detail="CSRF verification failed")
    return session
