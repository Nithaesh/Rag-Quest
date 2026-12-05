"""FastAPI application entrypoint and lifecycle management."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from apps.api.dependencies import ApiSettings
from apps.api.routes.chat import router as chat_router
from apps.api.routes.investigate import router as investigate_router
from core.agents.investigation.graph import build_investigation_graph
from core.agents.preflight import check_readiness
from core.agents.qa_graph import create_qa_graph
from core.agents.tool_registry import create_integrated_registry

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and tear down application-scoped registry and LangGraph instances."""
    settings = getattr(app.state, "settings", None) or ApiSettings()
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

    qa_graph = create_qa_graph(registry=registry)
    investigation_graph = build_investigation_graph(registry=registry)

    app.state.settings = settings
    app.state.registry = registry
    app.state.readiness = readiness
    app.state.qa_graph = qa_graph
    app.state.investigation_graph = investigation_graph
    app.state.evidence_cache = {}
    app.state.investigations = {}

    logger.info("RagQuest API started | tool_mode=%s", registry.mode)
    try:
        yield
    finally:
        app.state.qa_graph = None
        app.state.investigation_graph = None
        app.state.registry = None
        logger.info("RagQuest API stopped.")


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    """Create and configure the RagQuest FastAPI application."""
    cfg = settings or ApiSettings()
    app = FastAPI(
        title=cfg.api_title,
        version=cfg.api_version,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled API exception (%s)", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    app.include_router(chat_router)
    app.include_router(investigate_router)
    return app


app = create_app()
