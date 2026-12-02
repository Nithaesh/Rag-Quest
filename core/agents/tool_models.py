"""Shared tool contracts, input schemas, and registry metadata models."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ToolMode = Literal["mock", "real"]
ToolOwner = Literal["developer-a", "developer-b", "developer-c"]


class Evidence(BaseModel):
    """Standardized supporting evidence item returned by investigation tools.

    Supports both ``source_id``/``content`` and Developer A / frontend
    ``source_ref``/``text``/``locator`` fields seamlessly.
    """

    evidence_id: str = Field(..., min_length=1)
    source_type: str = Field(..., min_length=1)
    source_id: str = ""
    source_ref: str = ""
    locator: str = ""
    content: str = ""
    text: str = ""
    citation: str = Field(..., min_length=1)
    timestamp: str | None = None
    entities: list[str] = Field(default_factory=list)
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sync_alias_fields(self) -> Evidence:
        if not self.source_id and self.source_ref:
            self.source_id = self.source_ref
        elif not self.source_ref and self.source_id:
            self.source_ref = self.source_id

        if not self.content and self.text:
            self.content = self.text
        elif not self.text and self.content:
            self.text = self.content
        return self


class ToolResult(BaseModel):
    """Standardized result envelope returned by every registered tool."""

    success: bool = True
    tool_name: str = ""
    mode: ToolMode | None = None
    data: Any = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolDefinition(BaseModel):
    """Registry entry describing a tool, its input schema, and mock/real callables."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    owner: ToolOwner = "developer-c"
    input_schema: type[BaseModel]
    mock_fn: Callable[..., Any] | None = None
    real_fn: Callable[..., Any] | None = None

    def is_available(self, mode: ToolMode) -> bool:
        """Return True if an implementation exists for the requested execution mode."""
        return self.mock_fn is not None if mode == "mock" else self.real_fn is not None

    def to_summary(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of the tool definition."""
        return {
            "name": self.name,
            "description": self.description,
            "owner": self.owner,
            "input_schema": self.input_schema.model_json_schema(),
            "has_mock": self.mock_fn is not None,
            "has_real": self.real_fn is not None,
        }


# ---------------------------------------------------------------------------
# Developer A Tool Input Schemas (Ingestion & Retrieval)
# ---------------------------------------------------------------------------


class SearchDocumentsInput(BaseModel):
    """Input schema for Developer A's ``search_documents`` tool."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    k: int = Field(default=8, ge=1, le=100)
    filters: dict[str, Any] | None = None


class SearchCommsInput(BaseModel):
    """Input schema for Developer A's ``search_comms`` tool."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    k: int = Field(default=8, ge=1, le=100)
    filters: dict[str, Any] | None = None


class GetSourceCatalogInput(BaseModel):
    """Input schema for Developer A's ``get_source_catalog`` tool."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Developer B Tool Input Schemas (Structured Data, Logs, Entities & Evidence)
# ---------------------------------------------------------------------------


class QuerySqlInput(BaseModel):
    """Input schema for Developer B's ``query_sql`` tool."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1)
    max_rows: int = Field(default=200, ge=1, le=10000)


class RunValidatedSqlInput(BaseModel):
    """Input schema for Developer B's ``run_validated_sql`` tool."""

    model_config = ConfigDict(extra="forbid")

    sql: str = Field(..., min_length=1)


class SearchLogsInput(BaseModel):
    """Input schema for Developer B's ``search_logs`` tool."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    filters: dict[str, Any] | None = None
    limit: int = Field(default=50, ge=1, le=1000)


class ResolveEntityInput(BaseModel):
    """Input schema for Developer B's ``resolve_entity`` tool."""

    model_config = ConfigDict(extra="forbid")

    name_or_id: str = Field(..., min_length=1)


class BuildTimelineInput(BaseModel):
    """Input schema for Developer B's ``build_timeline`` tool."""

    model_config = ConfigDict(extra="forbid")

    entity_ids: list[str] = Field(..., min_length=1)
    start: str | None = None
    end: str | None = None


class GetSchemaCardsInput(BaseModel):
    """Input schema for Developer B's ``get_schema_cards`` tool."""

    model_config = ConfigDict(extra="forbid")


class VerifyClaimsInput(BaseModel):
    """Input schema for Developer B's ``verify_claims`` tool."""

    model_config = ConfigDict(extra="forbid")

    claims: list[Any]
    store: Any
