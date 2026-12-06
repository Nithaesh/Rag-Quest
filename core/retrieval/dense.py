"""Dense vector retrieval against local embedded Qdrant with FTS5 text hydration."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from threading import Lock
from typing import Any

from qdrant_client import QdrantClient, models

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.embed import Embedder, SentenceTransformerEmbedder, get_shared_embedder
from core.retrieval.bm25 import fetch_fts_chunks_by_ids
from core.retrieval.models import (
    DenseSearchError,
    RetrievedChunk,
    SearchFilters,
    SparseSearchError,
    normalize_filters,
)

_QDRANT_LOCK = Lock()
_QDRANT_CLIENTS: dict[str, QdrantClient] = {}
_QDRANT_LOCKED_UNTIL: dict[str, float] = {}
_QUERY_VEC_CACHE: dict[str, list[float]] = {}


def close_cached_qdrant_clients() -> None:
    """Close any cached embedded Qdrant clients so ingestion can acquire the store lock."""
    with _QDRANT_LOCK:
        for client in _QDRANT_CLIENTS.values():
            try:
                client.close()
            except Exception:
                pass
        _QDRANT_CLIENTS.clear()
        _QDRANT_LOCKED_UNTIL.clear()


def _match_condition(key: str, values: tuple[str, ...]) -> models.FieldCondition:
    if len(values) == 1:
        return models.FieldCondition(key=key, match=models.MatchValue(value=values[0]))
    return models.FieldCondition(key=key, match=models.MatchAny(any=list(values)))


def _version_filter_condition(versions: tuple[str, ...]) -> models.Condition:
    """Match version values whether stored as strings or integers in Qdrant payloads."""
    int_values = [int(v) for v in versions if v.isdigit()]
    if not int_values:
        return _match_condition("version", versions)

    should_clauses: list[models.Condition] = [_match_condition("version", versions)]
    if len(int_values) == 1:
        should_clauses.append(
            models.FieldCondition(key="version", match=models.MatchValue(value=int_values[0]))
        )
    else:
        should_clauses.append(
            models.FieldCondition(key="version", match=models.MatchAny(any=int_values))
        )
    return models.Filter(should=should_clauses)


def build_qdrant_filter(filters: SearchFilters) -> models.Filter | None:
    """Translate normalized SearchFilters into a Qdrant Filter(must=[...])."""
    must: list[models.Condition] = []

    if filters.source_types:
        must.append(_match_condition("source_type", filters.source_types))

    if filters.source_refs:
        must.append(_match_condition("source_ref", filters.source_refs))

    if filters.date_from is not None or filters.date_to is not None:
        must.append(
            models.FieldCondition(
                key="timestamp",
                range=models.DatetimeRange(
                    gte=filters.date_from,
                    lte=filters.date_to,
                ),
            )
        )

    if filters.doc_types:
        must.append(_match_condition("doc_type", filters.doc_types))

    if filters.versions:
        must.append(_version_filter_condition(filters.versions))

    if not must:
        return None
    return models.Filter(must=must)


class DenseRetriever:
    """Dense semantic retriever querying local embedded Qdrant and hydrating via FTS5."""

    def __init__(
        self,
        qdrant_path: Path | str | None = None,
        collection_name: str | None = None,
        fts_sqlite_path: Path | str | None = None,
        *,
        settings: RetrievalSettings | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        cfg = settings or (
            load_retrieval_settings()
            if (qdrant_path is None or collection_name is None or fts_sqlite_path is None)
            else None
        )

        if qdrant_path is not None:
            resolved_qdrant = Path(qdrant_path)
        else:
            assert cfg is not None
            resolved_qdrant = cfg.resolve_path(cfg.qdrant_path)

        if collection_name is not None:
            resolved_collection = collection_name.strip()
        else:
            assert cfg is not None
            resolved_collection = cfg.qdrant_collection

        if not resolved_collection:
            raise DenseSearchError("qdrant_collection must not be empty")

        if fts_sqlite_path is not None:
            resolved_fts = Path(fts_sqlite_path)
        else:
            assert cfg is not None
            resolved_fts = cfg.resolve_path(cfg.fts_sqlite_path)

        self.settings: RetrievalSettings | None = cfg
        self.qdrant_path: Path = resolved_qdrant
        self.collection_name: str = resolved_collection
        self.fts_sqlite_path: Path = resolved_fts
        self._embedder: Embedder | None = embedder

    def _get_embedder(self) -> Embedder:
        if self._embedder is None:
            cfg = self.settings or load_retrieval_settings()
            self._embedder = get_shared_embedder(
                cfg,
                # Pass the module-level symbol so existing monkeypatch-based
                # tests continue to substitute its factory.
                embedder_factory=SentenceTransformerEmbedder,
            )
        return self._embedder

    def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        filters: dict[str, Any] | SearchFilters | None = None,
        allowed_source_types: Sequence[str] | None = None,
    ) -> list[RetrievedChunk]:
        """Search Qdrant with Filter(must=[...]) via query_points() and hydrate text."""
        cfg = self.settings or load_retrieval_settings()
        limit = cfg.dense_top_k if top_k is None else top_k
        if limit < 1:
            raise DenseSearchError("top_k must be >= 1")

        normalized = normalize_filters(filters, allowed_source_types=allowed_source_types)
        if normalized.match_impossible:
            return []

        if not isinstance(query, str) or not query.strip():
            return []

        if not self.qdrant_path.exists() or not self.qdrant_path.is_dir():
            raise DenseSearchError(f"Qdrant store directory does not exist: {self.qdrant_path}")
        if not self.fts_sqlite_path.exists():
            raise DenseSearchError(
                f"SQLite FTS5 store does not exist for hydration: {self.fts_sqlite_path}"
            )

        resolved_path = str(self.qdrant_path.resolve())
        if _QDRANT_LOCKED_UNTIL.get(resolved_path, 0.0) > time.monotonic():
            raise DenseSearchError(
                f"Qdrant storage '{self.qdrant_path}' temporarily locked by another process."
            )
        try:
            cache_key = query.strip()
            query_vector = _QUERY_VEC_CACHE.get(cache_key)
            if query_vector is None:
                query_vector = self._get_embedder().embed_query(query)
                if len(_QUERY_VEC_CACHE) >= 512:
                    _QUERY_VEC_CACHE.clear()
                _QUERY_VEC_CACHE[cache_key] = query_vector
        except Exception as exc:
            raise DenseSearchError(f"Failed to embed query: {exc}") from exc

        qdrant_filter = build_qdrant_filter(normalized)
        is_temp = resolved_path.lower().startswith(str(Path(tempfile.gettempdir()).resolve()).lower())
        client: QdrantClient | None = None
        try:
            with _QDRANT_LOCK:
                if is_temp:
                    client = QdrantClient(path=str(self.qdrant_path))
                else:
                    client = _QDRANT_CLIENTS.get(resolved_path)
                    if client is None:
                        client = QdrantClient(path=str(self.qdrant_path))
                        _QDRANT_CLIENTS[resolved_path] = client
                if not client.collection_exists(self.collection_name):
                    raise DenseSearchError(
                        f"Qdrant collection '{self.collection_name}' does not exist in "
                        f"'{self.qdrant_path}'"
                    )

                response = client.query_points(
                    collection_name=self.collection_name,
                    query=query_vector,
                    query_filter=qdrant_filter,
                    limit=limit,
                    with_payload=True,
                    with_vectors=False,
                )
                points = list(response.points)
        except DenseSearchError:
            raise
        except Exception as exc:
            if "already accessed by another instance" in str(exc).lower():
                _QDRANT_LOCKED_UNTIL[resolved_path] = time.monotonic() + 30.0
            raise DenseSearchError(
                f"Failed to query Qdrant collection '{self.collection_name}' at "
                f"'{self.qdrant_path}': {exc}"
            ) from exc
        finally:
            if is_temp and client is not None:
                client.close()

        if not points:
            return []

        ordered_ids: list[str] = []
        for point in points:
            payload = point.payload or {}
            cid = str(payload.get("chunk_id") or "")
            if cid:
                ordered_ids.append(cid)

        try:
            fts_records = fetch_fts_chunks_by_ids(self.fts_sqlite_path, ordered_ids)
        except SparseSearchError as exc:
            raise DenseSearchError(
                f"Failed to hydrate dense hits from FTS5 '{self.fts_sqlite_path}': {exc}"
            ) from exc

        hits: list[RetrievedChunk] = []
        for rank, point in enumerate(points, start=1):
            payload = point.payload or {}
            chunk_id = str(payload.get("chunk_id") or "")
            if not chunk_id:
                continue
            record = fts_records.get(chunk_id)
            if record is None:
                continue

            merged_meta = {**payload, **record.metadata}
            score = float(point.score)
            hits.append(
                RetrievedChunk(
                    chunk_id=chunk_id,
                    source_id=record.source_id or str(payload.get("source_id") or ""),
                    source_type=record.source_type or str(payload.get("source_type") or ""),
                    source_ref=record.source_ref or str(payload.get("source_ref") or ""),
                    locator=record.locator or str(payload.get("locator") or ""),
                    text=record.text,
                    timestamp=record.timestamp or payload.get("timestamp"),
                    score=score,
                    metadata=merged_meta,
                    dense_rank=rank,
                    dense_score=score,
                )
            )

        return hits


def dense_search(
    query: str,
    *,
    top_k: int | None = None,
    filters: dict[str, Any] | SearchFilters | None = None,
    allowed_source_types: Sequence[str] | None = None,
    qdrant_path: Path | str | None = None,
    collection_name: str | None = None,
    fts_sqlite_path: Path | str | None = None,
    settings: RetrievalSettings | None = None,
    embedder: Embedder | None = None,
) -> list[RetrievedChunk]:
    """Convenience wrapper executing a single dense Qdrant search + FTS5 hydration."""
    retriever = DenseRetriever(
        qdrant_path=qdrant_path,
        collection_name=collection_name,
        fts_sqlite_path=fts_sqlite_path,
        settings=settings,
        embedder=embedder,
    )
    return retriever.search(
        query,
        top_k=top_k,
        filters=filters,
        allowed_source_types=allowed_source_types,
    )
