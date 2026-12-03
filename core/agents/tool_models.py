"""Shared tool contracts, input schemas, and registry metadata models."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ToolMode = Literal["mock", "real"]
ToolOwner = Literal["developer-a", "developer-b", "developer-c"]

_CITATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\[DOC:\s*[^\r\n\]#]+(?:#[^\r\n\]]+)?\]$"),
    re.compile(r"^\[SQL:\s*[A-Za-z0-9_]+:[^\r\n\]]+\]$"),
    re.compile(r"^\[LOG:\s*[^\r\n\]:]+:[^\r\n\]]+\]$"),
    re.compile(r"^\[EMAIL:\s*[^\r\n\]]+\]$"),
    re.compile(r"^\[SLACK:\s*[^\r\n\]]+\]$"),
)


def sanitize_doc_locator(locator: str, max_len: int = 80) -> str:
    """Clean a DOC locator: strip backticks/newlines, collapse spaces, word-truncate."""
    cleaned = re.sub(r"[\r\n\t]+", " ", (locator or "").replace("`", ""))
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip().strip("]")
    if not cleaned:
        return ""
    if re.fullmatch(r"p\d+", cleaned):
        return cleaned
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[:max_len]
    if " " in cut:
        word_cut = cut.rsplit(" ", 1)[0].strip()
        if word_cut:
            return word_cut
    return cut.strip()


def repair_citation(citation: str) -> str | None:
    """Repair formatting (newlines, backticks, long DOC locators); return None if empty."""
    if not isinstance(citation, str):
        return None
    cleaned = re.sub(r"[\r\n\t]+", " ", citation.replace("`", ""))
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned:
        return None
    if cleaned.startswith("[DOC:") and cleaned.endswith("]") and "#" in cleaned:
        prefix, loc = cleaned[:-1].split("#", 1)
        doc_ref = prefix[5:].strip()
        if not doc_ref:
            return None
        sanitized_loc = sanitize_doc_locator(loc)
        cleaned = f"[DOC: {doc_ref}#{sanitized_loc}]" if sanitized_loc else f"[DOC: {doc_ref}]"
    elif cleaned.startswith("[DOC:") and cleaned.endswith("]"):
        doc_ref = cleaned[5:-1].strip()
        if not doc_ref:
            return None
        cleaned = f"[DOC: {doc_ref}]"
    # Reject empty references like [EMAIL: ] or [SQL: table:]
    if assert_citation_format(cleaned):
        # Ensure reference body after prefix is not just whitespace
        inner = cleaned[1:-1]
        if ":" in inner:
            _, ref_part = inner.split(":", 1)
            if not ref_part.strip():
                return None
        return cleaned
    return None


def assert_citation_format(citation: str) -> bool:
    """Return True iff ``citation`` matches one of the five mandatory README citation formats."""
    if not isinstance(citation, str):
        return False
    cleaned = citation.strip()
    if (
        "\n" in cleaned
        or "\r" in cleaned
        or not cleaned.startswith("[")
        or not cleaned.endswith("]")
    ):
        return False
    inner = cleaned[1:-1]
    if ":" not in inner:
        return False
    _, ref_part = inner.split(":", 1)
    if not ref_part.strip():
        return False
    return any(pat.match(cleaned) for pat in _CITATION_PATTERNS)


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


def _coerce_filters(value: Any) -> dict[str, Any] | None:
    """Normalize LLM-generated filter shapes (e.g. list of {field, value}) into a dict."""
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, dict):
        return value or None
    if isinstance(value, list):
        merged: dict[str, Any] = {}
        for item in value:
            if isinstance(item, dict):
                key = item.get("field") or item.get("key") or item.get("name")
                if key is not None and "value" in item:
                    merged[str(key)] = item["value"]
                elif len(item) == 1:
                    merged.update(item)
        return merged or None
    return None


class SearchDocumentsInput(BaseModel):
    """Input schema for Developer A's ``search_documents`` tool."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    k: int = Field(default=8, ge=1, le=100)
    filters: dict[str, Any] | None = None

    @field_validator("filters", mode="before")
    @classmethod
    def _normalize_filters(cls, value: Any) -> dict[str, Any] | None:
        return _coerce_filters(value)


class SearchCommsInput(BaseModel):
    """Input schema for Developer A's ``search_comms`` tool."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    k: int = Field(default=8, ge=1, le=100)
    filters: dict[str, Any] | None = None

    @field_validator("filters", mode="before")
    @classmethod
    def _normalize_filters(cls, value: Any) -> dict[str, Any] | None:
        return _coerce_filters(value)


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
    use_llm: bool = True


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

    @field_validator("filters", mode="before")
    @classmethod
    def _normalize_filters(cls, value: Any) -> dict[str, Any] | None:
        return _coerce_filters(value)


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
