"""FastAPI application entrypoint and lifecycle management."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from apps.api.dependencies import ApiSettings
from apps.api.routes.chat import router as chat_router
from apps.api.routes.investigate import router as investigate_router
from apps.api.services.run_store import PersistentRunStore
from apps.api.services.security import (
    JsonLogFormatter,
    RequestContextMiddleware,
    SlidingWindowRateLimiter,
    get_current_request_id,
)
from core.agents.investigation.graph import build_investigation_graph
from core.agents.preflight import check_readiness
from core.agents.qa_graph import create_qa_graph
from core.agents.tool_registry import create_integrated_registry

logger = logging.getLogger(__name__)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        root.addHandler(handler)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and tear down application-scoped registry and LangGraph instances."""
    settings = getattr(app.state, "settings", None) or ApiSettings()
    _configure_logging(settings.log_level)

    registry = create_integrated_registry()
    if registry.mode == "real":
        try:
            from core.ingest.embed import get_shared_embedder

            get_shared_embedder()
        except Exception as exc:
            logger.warning("Startup embedder warm-up skipped: %s", exc)

    readiness = check_readiness(tool_mode=registry.mode)
    for comp_name, comp_status in readiness.components.items():
        if not comp_status.ready:
            logger.error(
                "Preflight component not ready | component=%s path=%s detail=%s",
                comp_name,
                comp_status.path,
                comp_status.detail,
            )

    run_store = PersistentRunStore(Path(settings.data_dir) / "runs.db")
    interrupted = run_store.mark_interrupted_runs_failed()
    if interrupted:
        logger.warning("Marked %d interrupted runs as failed on startup.", interrupted)

    qa_graph = create_qa_graph(registry=registry)
    investigation_graph = build_investigation_graph(registry=registry)

    app.state.settings = settings
    app.state.registry = registry
    app.state.readiness = readiness
    app.state.qa_graph = qa_graph
    app.state.investigation_graph = investigation_graph
    app.state.evidence_cache = {}
    app.state.investigations = {}
    app.state.run_store = run_store
    app.state.run_tasks = {}
    app.state.run_semaphore = asyncio.Semaphore(max(1, settings.max_concurrent_runs))
    app.state.rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.rate_limit_per_minute
    )

    logger.info("Clarion API started | tool_mode=%s", registry.mode)
    try:
        yield
    finally:
        tasks = list((getattr(app.state, "run_tasks", None) or {}).values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        app.state.qa_graph = None
        app.state.investigation_graph = None
        app.state.registry = None
        logger.info("Clarion API stopped.")


def _error_code_for_status(status_code: int) -> str:
    return {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        408: "REQUEST_TIMEOUT",
        409: "CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        422: "VALIDATION_ERROR",
        429: "RATE_LIMITED",
        502: "UPSTREAM_ERROR",
        503: "SERVICE_UNAVAILABLE",
    }.get(status_code, "INTERNAL_ERROR" if status_code >= 500 else "REQUEST_ERROR")


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    """Create and configure the Clarion FastAPI application."""
    cfg = settings or ApiSettings()
    app = FastAPI(
        title=cfg.api_title,
        version=cfg.api_version,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )

    @app.exception_handler(HTTPException)
    async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or get_current_request_id()
        msg = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": _error_code_for_status(exc.status_code),
                "message": msg,
                "detail": exc.detail,
                "request_id": req_id,
            },
            headers=exc.headers or {},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or get_current_request_id()
        first_err = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first_err.get("loc", []) if p != "body")
        reason = str(first_err.get("msg", "Invalid input."))
        msg = f"{loc}: {reason}" if loc else reason
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "code": "VALIDATION_ERROR",
                "message": msg,
                "detail": msg,
                "request_id": req_id,
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or get_current_request_id()
        logger.exception("Unhandled API exception (%s)", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "code": "INTERNAL_ERROR",
                "message": "An unexpected internal error occurred.",
                "detail": "Internal server error.",
                "request_id": req_id,
            },
        )

    app.include_router(chat_router)
    app.include_router(investigate_router)

    dist_dir = Path("apps/web/dist")
    if cfg.serve_static_frontend and dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def _serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith(("api/", "health")):
                raise HTTPException(status_code=404, detail="Not found.")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and candidate.is_relative_to(dist_dir.resolve()):
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html")

    return app


app = create_app()
