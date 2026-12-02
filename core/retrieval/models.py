"""Shared retrieval exceptions, chunk hit models, and metadata filter normalization."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.ingest.parse_text import normalize_utc_timestamp

DOC_SOURCE_TYPES: tuple[str, ...] = ("DOC", "PDF", "DOCX", "MARKDOWN", "TEXT")
COMMS_SOURCE_TYPES: tuple[str, ...] = ("EMAIL", "SLACK")


class RetrievalError(Exception):
    """Base exception for all hybrid retrieval errors."""


class DenseSearchError(RetrievalError):
    """Raised when querying local Qdrant or hydrating dense hits fails."""


class SparseSearchError(RetrievalError):
    """Raised when querying SQLite FTS5 fails."""


class RerankError(RetrievalError):
    """Raised when loading or running the cross-encoder reranker fails."""


class QueryTransformError(RetrievalError):
    """Raised when query rewriting fails unexpectedly."""


class RetrievedChunk(BaseModel):
    """Unified chunk search result with provenance and per-stage ranking metadata."""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    source_id: str = ""
    source_type: str
    source_ref: str
    locator: str = ""
    text: str
    timestamp: str | None = None
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
    dense_rank: int | None = None
    sparse_rank: int | None = None
    dense_score: float | None = None
    sparse_score: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None


class SearchFilters(BaseModel):
    """Normalized metadata filters shared by dense Qdrant and sparse FTS5 search."""

    model_config = ConfigDict(frozen=True)

    source_types: tuple[str, ...] = ()
    source_refs: tuple[str, ...] = ()
    date_from: str | None = None
    date_to: str | None = None
    doc_types: tuple[str, ...] = ()
    versions: tuple[str, ...] = ()
    match_impossible: bool = False


def _coerce_str_tuple(value: Any, *, uppercase: bool = False) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        raw_items = [value]
    elif (isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray))) or isinstance(
        value, (set, frozenset)
    ):
        raw_items = [str(item) for item in value if item is not None]
    else:
        raw_items = [str(value)]

    cleaned: list[str] = []
    for item in raw_items:
        stripped = item.strip()
        if not stripped:
            continue
        cleaned.append(stripped.upper() if uppercase else stripped)
    return tuple(dict.fromkeys(cleaned))


def _expand_source_types(types: tuple[str, ...]) -> tuple[str, ...]:
    expanded: list[str] = []
    for item in types:
        if item == "DOC":
            expanded.extend(DOC_SOURCE_TYPES)
        else:
            expanded.append(item)
    return tuple(dict.fromkeys(expanded))


def _normalize_date_bound(value: Any, *, is_upper_bound: bool) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        # Bare YYYY-MM-DD upper bounds should cover the full UTC calendar day.
        if is_upper_bound and len(stripped) == 10 and stripped[4] == "-" and stripped[7] == "-":
            stripped = f"{stripped}T23:59:59Z"
        value = stripped

    try:
        return normalize_utc_timestamp(value)
    except Exception as exc:
        raise RetrievalError(f"Invalid UTC date filter {value!r}: {exc}") from exc


def parse_utc_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into an aware UTC datetime, or None."""
    if not value:
        return None
    try:
        normalized = normalize_utc_timestamp(value)
        return datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone(UTC)
    except Exception:
        return None


def timestamp_in_range(
    timestamp: str | None,
    date_from: str | None,
    date_to: str | None,
) -> bool:
    """Return True if timestamp satisfies inclusive [date_from, date_to] UTC bounds."""
    if date_from is None and date_to is None:
        return True
    ts_dt = parse_utc_datetime(timestamp)
    if ts_dt is None:
        return False
    if date_from is not None:
        from_dt = parse_utc_datetime(date_from)
        if from_dt is not None and ts_dt < from_dt:
            return False
    if date_to is not None:
        to_dt = parse_utc_datetime(date_to)
        if to_dt is not None and ts_dt > to_dt:
            return False
    return True


def normalize_filters(
    filters: dict[str, Any] | SearchFilters | None = None,
    *,
    allowed_source_types: Sequence[str] | None = None,
) -> SearchFilters:
    """Normalize dict/SearchFilters and apply optional source_type scoping."""
    if isinstance(filters, SearchFilters):
        base = filters
    elif filters is None:
        base = SearchFilters()
    elif isinstance(filters, dict):
        requested_types = _expand_source_types(
            _coerce_str_tuple(filters.get("source_type"), uppercase=True)
        )
        source_refs = _coerce_str_tuple(filters.get("source_ref"))
        doc_types = _coerce_str_tuple(filters.get("doc_type"))
        versions = _coerce_str_tuple(filters.get("version"))
        date_from = _normalize_date_bound(filters.get("date_from"), is_upper_bound=False)
        date_to = _normalize_date_bound(filters.get("date_to"), is_upper_bound=True)
        impossible = False
        if date_from is not None and date_to is not None:
            from_dt = parse_utc_datetime(date_from)
            to_dt = parse_utc_datetime(date_to)
            if from_dt is not None and to_dt is not None and from_dt > to_dt:
                impossible = True

        base = SearchFilters(
            source_types=requested_types,
            source_refs=source_refs,
            date_from=date_from,
            date_to=date_to,
            doc_types=doc_types,
            versions=versions,
            match_impossible=impossible,
        )
    else:
        raise RetrievalError(f"Unsupported filters type: {type(filters).__name__}")

    if base.match_impossible or allowed_source_types is None:
        return base

    allowed_expanded = _expand_source_types(
        tuple(dict.fromkeys(str(item).strip().upper() for item in allowed_source_types if item))
    )
    if not allowed_expanded:
        return base.model_copy(update={"source_types": (), "match_impossible": True})

    if not base.source_types:
        return base.model_copy(update={"source_types": allowed_expanded})

    allowed_set = set(allowed_expanded)
    scoped = tuple(item for item in base.source_types if item in allowed_set)
    if not scoped:
        return base.model_copy(update={"source_types": (), "match_impossible": True})
    return base.model_copy(update={"source_types": scoped})
