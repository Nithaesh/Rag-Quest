"""Request and response schemas for chat and health endpoints."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class ChatRequest(BaseModel):
    """Validated user question payload for ``POST /api/chat`` and ``POST /api/chat/stream``."""

    question: str = Field(..., min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("question")
    @classmethod
    def _strip_and_validate_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question cannot be empty or whitespace only.")
        return cleaned


class ChatResponse(BaseModel):
    """Structured Q&A response returned by ``POST /api/chat``."""

    conversation_id: str
    question: str
    answer: str
    query_type: str
    citations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    sources_used: list[str] = Field(default_factory=list)
    tools_executed: list[str] = Field(default_factory=list)
    status: str
    tool_mode: str = "real"
    data_ready: bool = True
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """Backend health status returned by ``GET /health``."""

    status: str = "ok"
    service: str = "ragquest-api"
    version: str
    tool_mode: str
    graph_ready: bool
