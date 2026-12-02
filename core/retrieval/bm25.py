"""SQLite FTS5 BM25 sparse retrieval with query sanitization and metadata filtering."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.index import FTSChunkRecord
from core.retrieval.models import (
    RetrievedChunk,
    SearchFilters,
    SparseSearchError,
    normalize_filters,
    timestamp_in_range,
)

_TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


def sanitize_fts5_query(query: str) -> str | None:
    """Convert arbitrary user text into a safe FTS5 MATCH expression.

    Punctuation, quotes, column prefixes, and FTS5 operators (AND/OR/NOT/NEAR)
    are neutralized by extracting alphanumeric/underscore tokens and quoting each
    whitespace-delimited segment as a literal phrase (so ``EMP-001`` becomes
    ``"EMP 001"``). Returns ``None`` when no searchable tokens exist.
    """
    if not isinstance(query, str) or not query.strip():
        return None

    terms: list[str] = []
    for segment in query.split():
        tokens = _TOKEN_RE.findall(segment)
        if not tokens:
            continue
        phrase = " ".join(tok.replace('"', "") for tok in tokens if tok)
        if phrase:
            terms.append(f'"{phrase}"')

    if not terms:
        return None
    return " OR ".join(dict.fromkeys(terms))


def _open_readonly_fts(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite FTS5 database in read-only mode and verify chunks_fts."""
    if not db_path.exists():
        raise SparseSearchError(f"SQLite FTS5 database does not exist: {db_path}")
    if not db_path.is_file():
        raise SparseSearchError(f"SQLite FTS5 path is not a file: {db_path}")

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
        conn.row_factory = sqlite3.Row
        table_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'chunks_fts'"
        ).fetchone()
        if table_row is None:
            raise SparseSearchError(f"Table 'chunks_fts' not found in SQLite store: {db_path}")
        return conn
    except SparseSearchError:
        if conn is not None:
            conn.close()
        raise
    except Exception as exc:
        if conn is not None:
            conn.close()
        raise SparseSearchError(
            f"Failed to open SQLite FTS5 database '{db_path}': {exc}"
        ) from exc


def _row_to_fts_record(row: sqlite3.Row) -> FTSChunkRecord:
    raw_meta = row["metadata"]
    parsed_meta: dict[str, Any] = {}
    if isinstance(raw_meta, str) and raw_meta:
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                parsed_meta = loaded
        except json.JSONDecodeError as exc:
            raise SparseSearchError(
                f"Corrupt metadata JSON for chunk '{row['chunk_id']}': {exc}"
            ) from exc

    raw_ts = row["timestamp"]
    timestamp = str(raw_ts) if raw_ts not in (None, "") else None
    return FTSChunkRecord(
        chunk_id=str(row["chunk_id"]),
        source_id=str(row["source_id"]),
        text=str(row["text"]),
        source_type=str(row["source_type"]),
        source_ref=str(row["source_ref"]),
        locator=str(row["locator"] or ""),
        timestamp=timestamp,
        metadata=parsed_meta,
    )


def fetch_fts_chunks_by_ids(
    db_path: Path,
    chunk_ids: Sequence[str],
) -> dict[str, FTSChunkRecord]:
    """Read-only batch lookup of FTS5 chunk records by chunk_id."""
    unique_ids = list(dict.fromkeys(cid for cid in chunk_ids if cid))
    if not unique_ids:
        return {}

    conn = _open_readonly_fts(db_path)
    records: dict[str, FTSChunkRecord] = {}
    batch_size = 500
    try:
        for start in range(0, len(unique_ids), batch_size):
            batch = unique_ids[start : start + batch_size]
            placeholders = ", ".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT chunk_id, source_id, text, source_type, source_ref, locator,
                       timestamp, metadata
                FROM chunks_fts
                WHERE chunk_id IN ({placeholders})
                """,
                batch,
            ).fetchall()
            for row in rows:
                record = _row_to_fts_record(row)
                records[record.chunk_id] = record
    except SparseSearchError:
        raise
    except Exception as exc:
        raise SparseSearchError(f"Failed batch FTS5 chunk lookup in '{db_path}': {exc}") from exc
    finally:
        conn.close()

    return records


def _build_sql_filters(filters: SearchFilters) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if filters.source_types:
        placeholders = ", ".join("?" for _ in filters.source_types)
        clauses.append(f"source_type IN ({placeholders})")
        params.extend(filters.source_types)

    if filters.source_refs:
        placeholders = ", ".join("?" for _ in filters.source_refs)
        clauses.append(f"source_ref IN ({placeholders})")
        params.extend(filters.source_refs)

    if filters.date_from is not None or filters.date_to is not None:
        clauses.append("timestamp IS NOT NULL AND timestamp != ''")

    if filters.doc_types:
        placeholders = ", ".join("?" for _ in filters.doc_types)
        clauses.append(f"CAST(json_extract(metadata, '$.doc_type') AS TEXT) IN ({placeholders})")
        params.extend(filters.doc_types)

    if filters.versions:
        placeholders = ", ".join("?" for _ in filters.versions)
        clauses.append(f"CAST(json_extract(metadata, '$.version') AS TEXT) IN ({placeholders})")
        params.extend(filters.versions)

    return clauses, params


class BM25Retriever:
    """Lexical BM25 retriever backed by local SQLite FTS5."""

    def __init__(
        self,
        fts_sqlite_path: Path | str | None = None,
        *,
        settings: RetrievalSettings | None = None,
    ) -> None:
        cfg = settings or (load_retrieval_settings() if fts_sqlite_path is None else None)
        if fts_sqlite_path is not None:
            resolved_path = Path(fts_sqlite_path)
        else:
            assert cfg is not None
            resolved_path = cfg.resolve_path(cfg.fts_sqlite_path)

        self.settings: RetrievalSettings | None = cfg
        self.fts_sqlite_path: Path = resolved_path

    def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        filters: dict[str, Any] | SearchFilters | None = None,
        allowed_source_types: Sequence[str] | None = None,
    ) -> list[RetrievedChunk]:
        """Run BM25 lexical search with FTS5 sanitization and metadata filtering."""
        cfg = self.settings or load_retrieval_settings()
        limit = cfg.sparse_top_k if top_k is None else top_k
        if limit < 1:
            raise SparseSearchError("top_k must be >= 1")

        normalized = normalize_filters(filters, allowed_source_types=allowed_source_types)
        if normalized.match_impossible:
            return []

        fts_query = sanitize_fts5_query(query)
        conn = _open_readonly_fts(self.fts_sqlite_path)
        try:
            if fts_query is None:
                return []

            filter_clauses, filter_params = _build_sql_filters(normalized)
            where_sql = " AND ".join(["chunks_fts MATCH ?", *filter_clauses])
            # Overfetch when UTC bounds are present so Python datetime checks remain exact.
            sql_limit = (
                max(limit * 5, 100)
                if (normalized.date_from is not None or normalized.date_to is not None)
                else limit
            )
            sql = f"""
                SELECT chunk_id, source_id, text, source_type, source_ref, locator,
                       timestamp, metadata, bm25(chunks_fts) AS bm25_score
                FROM chunks_fts
                WHERE {where_sql}
                ORDER BY bm25(chunks_fts) ASC
                LIMIT ?
            """
            rows = conn.execute(sql, [fts_query, *filter_params, sql_limit]).fetchall()
        except SparseSearchError:
            raise
        except Exception as exc:
            raise SparseSearchError(
                f"Failed to query SQLite FTS5 store '{self.fts_sqlite_path}': {exc}"
            ) from exc
        finally:
            conn.close()

        hits: list[RetrievedChunk] = []
        for row in rows:
            record = _row_to_fts_record(row)
            if not timestamp_in_range(record.timestamp, normalized.date_from, normalized.date_to):
                continue

            raw_bm25 = float(row["bm25_score"])
            # SQLite bm25() returns negative scores (more negative = stronger match).
            relevance = -raw_bm25 if raw_bm25 <= 0.0 else 1.0 / (1.0 + raw_bm25)
            rank = len(hits) + 1
            hits.append(
                RetrievedChunk(
                    chunk_id=record.chunk_id,
                    source_id=record.source_id,
                    source_type=record.source_type,
                    source_ref=record.source_ref,
                    locator=record.locator,
                    text=record.text,
                    timestamp=record.timestamp,
                    score=relevance,
                    metadata=dict(record.metadata),
                    sparse_rank=rank,
                    sparse_score=relevance,
                )
            )
            if len(hits) >= limit:
                break

        return hits


def bm25_search(
    query: str,
    *,
    top_k: int | None = None,
    filters: dict[str, Any] | SearchFilters | None = None,
    allowed_source_types: Sequence[str] | None = None,
    fts_sqlite_path: Path | str | None = None,
    settings: RetrievalSettings | None = None,
) -> list[RetrievedChunk]:
    """Convenience wrapper executing a single BM25 search against SQLite FTS5."""
    retriever = BM25Retriever(fts_sqlite_path=fts_sqlite_path, settings=settings)
    return retriever.search(
        query,
        top_k=top_k,
        filters=filters,
        allowed_source_types=allowed_source_types,
    )
