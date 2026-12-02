"""FastAPI settings and request-scoped dependency providers."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, status
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.agents.tool_registry import ToolRegistry


class ApiSettings(BaseSettings):
    """Configuration for the Stage 4 FastAPI backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    api_title: str = "RagQuest API"
    api_version: str = "0.1.0"
    api_cors_origins: str = "http://localhost:3000,http://localhost:5173"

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
    """Return the compiled Stage 3 LangGraph Q&A workflow stored on ``app.state``."""
    graph = getattr(request.app.state, "qa_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Q&A workflow is not initialized.",
        )
    return graph
