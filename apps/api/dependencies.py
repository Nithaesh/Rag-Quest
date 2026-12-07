"""FastAPI settings and request-scoped dependency providers."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, status
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.agents.tool_registry import ToolRegistry


class ApiSettings(BaseSettings):
    """Configuration for the Stage 4+ FastAPI backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    api_title: str = "Clarion API"
    api_version: str = "0.2.0"
    api_cors_origins: str = (
        "http://localhost:3000,http://localhost:5173,http://127.0.0.1:5173"
    )
    data_dir: str = "data/store"
    raw_data_dir: str = "data/raw"
    max_concurrent_runs: int = 3
    rate_limit_per_minute: int = 30
    max_upload_mb: int = 25
    log_level: str = "INFO"
    public_base_url: str = ""
    serve_static_frontend: bool = True

    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins cleanly."""
        return [origin.strip() for origin in self.api_cors_origins.split(",") if origin.strip()]


def get_api_settings(request: Request) -> ApiSettings:
    """Return ``ApiSettings`` stored on ``app.state``."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return ApiSettings()
    return settings


def get_tool_registry(request: Request) -> ToolRegistry:
    """Return the active ``ToolRegistry`` stored on ``app.state``."""
    registry = getattr(request.app.state, "registry", None)
    if registry is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tool registry is not initialized.",
        )
    return registry


def get_qa_graph(request: Request) -> Any:
    """Return the compiled Stage 3/5 LangGraph Q&A workflow stored on ``app.state``."""
    graph = getattr(request.app.state, "qa_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Q&A workflow is not initialized.",
        )
    return graph


def get_investigation_graph(request: Request) -> Any:
    """Return the compiled Stage 6 LangGraph investigation workflow stored on ``app.state``."""
    graph = getattr(request.app.state, "investigation_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Investigation workflow is not initialized.",
        )
    return graph


def get_evidence_cache(request: Request) -> dict[str, dict[str, Any]]:
    """Return the request-accessible evidence lookup map stored on ``app.state``."""
    cache = getattr(request.app.state, "evidence_cache", None)
    if cache is None:
        cache = {}
        request.app.state.evidence_cache = cache
    return cache


def get_investigations_store(request: Request) -> dict[str, dict[str, Any]]:
    """Return the in-memory investigation run store on ``app.state``."""
    store = getattr(request.app.state, "investigations", None)
    if store is None:
        store = {}
        request.app.state.investigations = store
    return store


def get_persistent_run_store(request: Request) -> Any:
    """Return the SQLite-backed ``PersistentRunStore`` if initialized."""
    return getattr(request.app.state, "run_store", None)


def get_rate_limiter(request: Request) -> Any:
    """Return the per-IP rate limiter on ``app.state``."""
    return getattr(request.app.state, "rate_limiter", None)
