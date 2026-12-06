"""FastAPI application entrypoint, middleware, and lifecycle wiring."""

from __future__ import annotations

import os
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.api import (
    library as library_api,
    artifacts as artifacts_api,
    files as files_api,
    auth as auth_api,
    chat_stream as chat_stream_api,
    chats as chats_api,
    memory as memory_api,
    models as models_api,
    resources as resources_api,
    search as search_api,
    settings as settings_api,
    tools as tools_api,
    work as work_api,
    work_projects as work_projects_api,
    work_terminal as work_terminal_api,
)
from backend.api.deps import AppState, require_auth
from backend.config.loader import HUB_ROOT, load_config, resolve_storage_paths
from backend.context.manager import ContextManager
from backend.database.db import Database
from backend.inference.lifecycle import InferenceManager
from backend.inference.resource_manager import GlobalResourceManager
from backend.work.container import PodmanWorkRuntime
from backend.work.store import WorkStore
from backend.work.worker import WorkJobManager
from backend.models.catalog import ModelCatalog
from backend.security.network_status import inspect_gateway_and_adguard
from backend.search.searxng_client import SearXNGClient
from backend.security.auth import AuthManager, RateLimiter
from backend.tools.math_tools import register_math_tools
from backend.tools.file_tools import register_file_tools
from backend.tools.registry import ToolRegistry
from backend.tools.sandbox import SandboxExecutor
from backend.tools.web_tools import register_web_tools


def create_app(
    *,
    config_path: Path | None = None,
    base_dir: Path = HUB_ROOT,
    external_inference_url: str | None = None,
    searx_transport=None,
    fetch_transport=None,
    resolve_dns: bool = True,
) -> FastAPI:
    """Construct a fully wired FastAPI instance (supports test overrides)."""
    cfg, resolved_cfg_path = load_config(config_path=config_path, base_dir=base_dir)
    paths = resolve_storage_paths(cfg, base_dir=base_dir)

    db = Database(paths["db_path"])
    from backend.library.service import Library, LibraryError
    from backend.library.previews import Previews
    library = Library(db, paths['data_dir'] / 'library', max_file=cfg.library.max_file_bytes, max_total=cfg.library.max_total_bytes)
    auth = AuthManager(paths["secrets_file"], session_ttl_hours=cfg.auth.session_ttl_hours)
    auth.ensure_user_from_env(cfg.auth.username)

    login_limiter = RateLimiter(cfg.auth.login_max_attempts, cfg.auth.login_window_s)
    api_limiter = RateLimiter(cfg.server.request_rate_limit_rpm, 60)

    catalog = ModelCatalog(cfg, db.get_model_profiles())
    catalog.scan()

    inference = InferenceManager(
        cfg,
        data_dir=paths["data_dir"],
        logs_dir=paths["logs_dir"],
        external_base_url=external_inference_url,
    )
    resource_manager = GlobalResourceManager(cfg, catalog, inference)
    work_store = WorkStore(db, paths["data_dir"])
    work_runtime = PodmanWorkRuntime(cfg, work_store)
    from backend.rag.service import Retrieval
    retrieval = Retrieval(library)
    from backend.work.agent import AutonomousWorkAgent
    work_manager = WorkJobManager(work_store, catalog, resource_manager, runner_fn=AutonomousWorkAgent(work_runtime, inference, retrieval, cfg.auth.username))
    context_manager = ContextManager(cfg.context, db)
    searx_client = SearXNGClient(cfg.search, transport=searx_transport)
    sandbox = SandboxExecutor(
        cfg.tools,
        artifacts_dir=paths["artifacts_dir"],
        sessions_dir=paths["sessions_dir"],
    )
    tools = ToolRegistry(max_output_chars=cfg.tools.max_output_chars)
    register_web_tools(
        tools,
        searx_client,
        cfg.search,
        resolve_dns=resolve_dns,
        fetch_transport=fetch_transport,
    )
    register_math_tools(tools, sandbox)
    register_file_tools(tools, paths["artifacts_dir"])

    state = AppState(
        retrieval=retrieval,
        library=library,
        library_previews=Previews(library),
        cfg=cfg,
        config_path=resolved_cfg_path,
        paths=paths,
        db=db,
        auth=auth,
        login_limiter=login_limiter,
        api_limiter=api_limiter,
        catalog=catalog,
        inference=inference,
        context_manager=context_manager,
        searx_client=searx_client,
        sandbox=sandbox,
        tools=tools,
        resource_manager=resource_manager,
        work_store=work_store,
        work_manager=work_manager,
        work_runtime=work_runtime,
    )

    from backend.notebook.service import NotebookService
    from backend.api.notebook import router as notebook_router
    state.notebook_service = NotebookService(state)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        inference.start_background_tasks()
        telegram = None
        telegram_task = None
        try:
            await work_runtime.stop_all_containers()
            await work_manager.start()
            await retrieval.start()
            await state.notebook_service.start()
            if os.environ.get("RIGEL_TELEGRAM_ENABLED") == "1":
                from backend.telegram.bot import TelegramBot, config_from_env
                token, allowed = config_from_env()
                telegram = TelegramBot(state, token, allowed)
                telegram_task = asyncio.create_task(telegram.run())
            yield
        finally:
            if telegram:
                await telegram.stop()
            if telegram_task:
                telegram_task.cancel()
                await asyncio.gather(telegram_task, return_exceptions=True)
            await state.notebook_service.stop()
            await retrieval.stop()
            await work_manager.stop()
            await work_runtime.stop_all_containers()
            await resource_manager.shutdown()
            await inference.stop_background_tasks()
            await inference.unload()

    app = FastAPI(title="Rigel AI Hub", version="2.0.0", lifespan=lifespan)
    app.state.hub = state
    from backend.library.upload_limit import LibraryUploadLimit
    app.add_middleware(LibraryUploadLimit, limit=cfg.library.max_file_bytes + 1024*1024)

    if cfg.server.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.server.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "X-CSRF-Token"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp: Response = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self'; connect-src 'self' ws: wss:; frame-ancestors 'self';",
        )
        return resp

    @app.exception_handler(LibraryError)
    async def library_error(_request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=exc.status, content={'detail': {'code': exc.code}})

    app.include_router(notebook_router)
    app.include_router(library_api.router)
    app.include_router(auth_api.router)
    app.include_router(models_api.router)
    app.include_router(chats_api.router)
    app.include_router(chat_stream_api.router)
    app.include_router(artifacts_api.router)
    app.include_router(files_api.router)
    app.include_router(tools_api.router)
    app.include_router(search_api.router)
    app.include_router(settings_api.router)
    app.include_router(memory_api.router)
    app.include_router(resources_api.router)
    app.include_router(work_api.router)
    app.include_router(work_projects_api.router)
    app.include_router(work_terminal_api.router)

    frontend_dir = HUB_ROOT / "frontend"

    def _compute_asset_version() -> str:
        import hashlib

        h = hashlib.sha256()
        for p in sorted(frontend_dir.rglob("*")):
            if p.is_file() and p.suffix in {".html", ".css", ".js", ".svg", ".ico"} and "node_modules" not in p.parts:
                h.update(p.relative_to(frontend_dir).as_posix().encode("utf-8") + b"\0")
                h.update(p.read_bytes())
        return h.hexdigest()[:12]

    class RevalidatingStaticFiles(StaticFiles):
        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-cache"
            return response

    if frontend_dir.is_dir():
        app.mount("/static", RevalidatingStaticFiles(directory=str(frontend_dir)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon_ico():
        ico = frontend_dir / "favicon.ico"
        if ico.is_file():
            return FileResponse(ico, media_type="image/x-icon", headers={"Cache-Control": "public, max-age=3600"})
        svg = frontend_dir / "favicon.svg"
        if svg.is_file():
            return FileResponse(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})
        return Response(status_code=204)

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon_svg():
        svg = frontend_dir / "favicon.svg"
        if svg.is_file():
            return FileResponse(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})
        return Response(status_code=204)

    @app.get("/", response_class=HTMLResponse)
    async def index():
        idx = frontend_dir / "index.html"
        if not idx.is_file():
            return HTMLResponse("<h1>Rigel AI Hub frontend missing</h1>", status_code=500)
        asset_v = _compute_asset_version()
        html = idx.read_text(encoding="utf-8").replace("{{ASSET_V}}", asset_v)
        return HTMLResponse(
            html,
            headers={"Cache-Control": "no-store, max-age=0", "X-Rigel-Asset-Version": asset_v},
        )

    @app.get("/healthz")
    async def healthz():
        offline_mode = os.environ.get("RIGEL_OFFLINE_MODE") == "1"
        try:
            sb_backend = state.sandbox.detect_backend()
        except Exception:
            sb_backend = "unavailable"
        return {
            "ok": True,
            "hub": "ok",
            "model_state": state.inference.state.value,
            "active_model": state.inference.active_model.label if state.inference.active_model else None,
            "offline_mode": offline_mode,
            "search_enabled": state.cfg.search.enabled,
            "sandbox": sb_backend,
        }

    @app.get("/api/health")
    async def detailed_health(request: Request, _session=Depends(require_auth)):
        search_health = (
            await state.searx_client.check_health(probe_json=False)
            if state.cfg.search.enabled
            else {"agent": {"ok": False, "diagnosis": "disabled"}, "personal": {"ok": False, "diagnosis": "disabled"}}
        )
        degraded: list[str] = []
        if state.cfg.search.enabled:
            if not search_health.get("agent", {}).get("ok"):
                degraded.append("agent_search")
            if not search_health.get("personal", {}).get("ok"):
                degraded.append("personal_search")
        try:
            sb_backend = state.sandbox.detect_backend()
        except Exception:
            sb_backend = "unavailable"
            degraded.append("sandbox")
        if state.inference.external_base_url:
            prov = {"status": "external", "reason": "External inference endpoint configured"}
        else:
            prov = state.inference.backend.provenance()
            if prov.get("status") != "verified":
                degraded.append("inference_provenance")
        caps = state.inference.capabilities()
        gw_ag = inspect_gateway_and_adguard(state.cfg)
        return {
            "ok": True,
            "hub": {"ok": True},
            "offline_mode": os.environ.get("RIGEL_OFFLINE_MODE") == "1",
            "inference": {
                "state": state.inference.state.value,
                "active_model": state.inference.active_model.label if state.inference.active_model else None,
                "last_error": state.inference.last_error,
                "backend_provenance": prov,
                "backend_capabilities": {
                    "discrete_vulkan_device": caps.discrete_vulkan_device,
                    "supports_out_of_core_moe": caps.supports_out_of_core_moe,
                    "supports_no_repack": caps.supports_no_repack,
                },
            },
            "search": search_health,
            "sandbox": {"ok": sb_backend != "unavailable", "backend": sb_backend},
            "networking": gw_ag,
            "degraded_services": degraded,
        }

    return app


app = create_app() if os.environ.get("RIGEL_HUB_SKIP_DEFAULT_APP") != "1" else None
