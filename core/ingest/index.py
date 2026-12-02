"""Local embedded Qdrant and SQLite FTS5 index writers for RagQuest."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import QdrantClient, models

from core.ingest.chunk import Chunk
from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.embed import Embedder, SentenceTransformerEmbedder
from core.ingest.exceptions import EmbeddingError, IndexingError

CHUNK_POINT_NAMESPACE = uuid.UUID("7f3b8c9a-2d1e-4f5a-9b6c-1e2d3f4a5b6c")
_EXCLUDED_PAYLOAD_KEYS: frozenset[str] = frozenset({"text", "raw_text", "body", "content"})

_FTS_TABLE_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    text,
    source_type,
    source_ref,
    locator,
    timestamp,
    metadata UNINDEXED,
    source_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def chunk_point_id(chunk_id: str) -> str:
    """Return a deterministic UUID5 point ID string for a chunk_id."""
    if not chunk_id or not chunk_id.strip():
        raise IndexingError("chunk_id must not be empty")
    return str(uuid.uuid5(CHUNK_POINT_NAMESPACE, chunk_id))


def _sanitize_json_value(value: Any) -> Any:
    """Convert nested values (such as Path objects) into JSON-serializable primitives."""
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {str(k): _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_json_value(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def build_qdrant_payload(chunk: Chunk) -> dict[str, Any]:
    """Build Evidence-aligned Qdrant payload excluding raw chunk text."""
    payload: dict[str, Any] = {}
    for key, value in chunk.metadata.items():
        if key in _EXCLUDED_PAYLOAD_KEYS:
            continue
        payload[str(key)] = _sanitize_json_value(value)

    payload.update(
        {
            "chunk_id": chunk.chunk_id,
            "source_type": chunk.source_type,
            "source_id": chunk.source_id,
            "source_ref": chunk.source_ref,
            "locator": chunk.locator,
            "chunk_index": chunk.chunk_index,
            "token_count": chunk.token_count,
            "timestamp": chunk.timestamp,
        }
    )
    return payload


class FTSChunkRecord(BaseModel):
    """Chunk record retrieved from the SQLite FTS5 store."""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    source_id: str
    text: str
    source_type: str
    source_ref: str
    locator: str = ""
    timestamp: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QdrantIndexWriter:
    """Local embedded Qdrant writer with Cosine similarity and clean resource closing."""

    def __init__(
        self,
        qdrant_path: Path | str | None = None,
        collection_name: str | None = None,
        *,
        settings: RetrievalSettings | None = None,
        upsert_batch_size: int = 128,
    ) -> None:
        if upsert_batch_size < 1:
            raise IndexingError("upsert_batch_size must be >= 1")

        cfg = settings if settings is not None else (
            load_retrieval_settings() if (qdrant_path is None or collection_name is None) else None
        )
        if qdrant_path is not None:
            resolved_path = Path(qdrant_path)
        else:
            assert cfg is not None
            resolved_path = cfg.resolve_path(cfg.qdrant_path)

        if collection_name is not None:
            resolved_collection = collection_name.strip()
        else:
            assert cfg is not None
            resolved_collection = cfg.qdrant_collection

        if not resolved_collection:
            raise IndexingError("qdrant_collection must not be empty")

        self.qdrant_path: Path = resolved_path
        self.collection_name: str = resolved_collection
        self.upsert_batch_size: int = upsert_batch_size
        self._client: QdrantClient | None = None

        try:
            self.qdrant_path.mkdir(parents=True, exist_ok=True)
            self._client = QdrantClient(path=str(self.qdrant_path))
        except Exception as exc:
            raise IndexingError(
                f"Failed to open local Qdrant store at '{self.qdrant_path}': {exc}"
            ) from exc

    def __enter__(self) -> QdrantIndexWriter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying Qdrant client to release local storage locks."""
        if self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def _require_client(self) -> QdrantClient:
        if self._client is None:
            raise IndexingError("QdrantIndexWriter is closed")
        return self._client

    def ensure_collection(self, vector_size: int) -> None:
        """Create the target collection with Cosine distance if it does not exist."""
        if vector_size < 1:
            raise IndexingError("vector_size must be >= 1")
        client = self._require_client()
        try:
            if not client.collection_exists(self.collection_name):
                client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=models.VectorParams(
                        size=vector_size,
                        distance=models.Distance.COSINE,
                    ),
                )
                return

            info = client.get_collection(self.collection_name)
            vectors_cfg = info.config.params.vectors
            existing_size = getattr(vectors_cfg, "size", None)
            if isinstance(existing_size, int) and existing_size != vector_size:
                raise IndexingError(
                    f"Qdrant collection '{self.collection_name}' expects vector size "
                    f"{existing_size}, got {vector_size}"
                )
        except IndexingError:
            raise
        except Exception as exc:
            raise IndexingError(
                f"Failed to ensure Qdrant collection '{self.collection_name}': {exc}"
            ) from exc

    def delete_source(self, source_id: str) -> None:
        """Delete all points belonging to source_id from the collection."""
        client = self._require_client()
        try:
            if not client.collection_exists(self.collection_name):
                return
            client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="source_id",
                                match=models.MatchValue(value=source_id),
                            )
                        ]
                    )
                ),
                wait=True,
            )
        except Exception as exc:
            raise IndexingError(
                f"Failed to delete Qdrant chunks for source '{source_id}': {exc}"
            ) from exc

    def upsert_chunks(
        self,
        chunks: Sequence[Chunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        """Idempotently upsert chunk vectors and metadata payloads into Qdrant."""
        if len(chunks) != len(vectors):
            raise IndexingError(
                f"Chunk/vector count mismatch: {len(chunks)} chunks vs {len(vectors)} vectors"
            )
        if not chunks:
            return 0

        vector_size = len(vectors[0])
        self.ensure_collection(vector_size)
        client = self._require_client()

        points: list[models.PointStruct] = []
        for chunk, vec in zip(chunks, vectors, strict=True):
            if len(vec) != vector_size:
                raise IndexingError(
                    f"Inconsistent vector dimension for chunk '{chunk.chunk_id}': "
                    f"expected {vector_size}, got {len(vec)}"
                )
            points.append(
                models.PointStruct(
                    id=chunk_point_id(chunk.chunk_id),
                    vector=[float(x) for x in vec],
                    payload=build_qdrant_payload(chunk),
                )
            )

        try:
            for start in range(0, len(points), self.upsert_batch_size):
                batch = points[start : start + self.upsert_batch_size]
                client.upsert(
                    collection_name=self.collection_name,
                    points=batch,
                    wait=True,
                )
        except Exception as exc:
            raise IndexingError(
                f"Failed to upsert {len(points)} point(s) into Qdrant "
                f"'{self.collection_name}': {exc}"
            ) from exc

        return len(points)

    def count(self) -> int:
        """Return total number of points currently stored in the collection."""
        client = self._require_client()
        try:
            if not client.collection_exists(self.collection_name):
                return 0
            return int(client.count(collection_name=self.collection_name, exact=True).count)
        except Exception as exc:
            raise IndexingError(
                f"Failed to count points in Qdrant '{self.collection_name}': {exc}"
            ) from exc


class FTSIndexWriter:
    """SQLite FTS5 lexical index writer and chunk lookup store."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        settings: RetrievalSettings | None = None,
    ) -> None:
        if db_path is not None:
            resolved_path = Path(db_path)
        else:
            cfg = settings or load_retrieval_settings()
            resolved_path = cfg.resolve_path(cfg.fts_sqlite_path)

        self.db_path: Path = resolved_path
        self._conn: sqlite3.Connection | None = None

        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute(_FTS_TABLE_SQL)
            conn.commit()
            self._conn = conn
        except Exception as exc:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            raise IndexingError(
                f"Failed to initialize SQLite FTS5 index at '{self.db_path}': {exc}"
            ) from exc

    def __enter__(self) -> FTSIndexWriter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the SQLite database connection."""
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise IndexingError("FTSIndexWriter is closed")
        return self._conn

    def delete_source(self, source_id: str) -> int:
        """Delete all FTS5 rows belonging to source_id and return deleted count."""
        conn = self._require_conn()
        try:
            with conn:
                cursor = conn.execute(
                    "DELETE FROM chunks_fts WHERE source_id = ?",
                    (source_id,),
                )
            return int(cursor.rowcount)
        except Exception as exc:
            raise IndexingError(
                f"Failed to delete FTS5 chunks for source '{source_id}': {exc}"
            ) from exc

    def upsert_chunks(self, chunks: Sequence[Chunk]) -> int:
        """Idempotently upsert chunk records into the SQLite FTS5 table."""
        if not chunks:
            return 0

        conn = self._require_conn()
        chunk_ids = [(chunk.chunk_id,) for chunk in chunks]
        rows: list[tuple[str, str, str, str, str, str | None, str, str]] = []
        for chunk in chunks:
            meta_payload = _sanitize_json_value(
                {
                    **chunk.metadata,
                    "source_id": chunk.source_id,
                    "chunk_index": chunk.chunk_index,
                    "token_count": chunk.token_count,
                }
            )
            meta_json = json.dumps(meta_payload, ensure_ascii=False, sort_keys=True)
            rows.append(
                (
                    chunk.chunk_id,
                    chunk.text,
                    chunk.source_type,
                    chunk.source_ref,
                    chunk.locator,
                    chunk.timestamp,
                    meta_json,
                    chunk.source_id,
                )
            )

        try:
            with conn:
                conn.executemany("DELETE FROM chunks_fts WHERE chunk_id = ?", chunk_ids)
                conn.executemany(
                    """
                    INSERT INTO chunks_fts (
                        chunk_id,
                        text,
                        source_type,
                        source_ref,
                        locator,
                        timestamp,
                        metadata,
                        source_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
        except Exception as exc:
            raise IndexingError(
                f"Failed to upsert {len(rows)} chunk(s) into SQLite FTS5: {exc}"
            ) from exc

        return len(rows)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> FTSChunkRecord:
        raw_meta = row["metadata"]
        parsed_meta: dict[str, Any] = {}
        if isinstance(raw_meta, str) and raw_meta:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                parsed_meta = loaded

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

    def get_chunk(self, chunk_id: str) -> FTSChunkRecord | None:
        """Retrieve a single indexed chunk record by chunk_id, or None if absent."""
        conn = self._require_conn()
        try:
            row = conn.execute(
                """
                SELECT chunk_id, source_id, text, source_type, source_ref, locator,
                       timestamp, metadata
                FROM chunks_fts
                WHERE chunk_id = ?
                LIMIT 1
                """,
                (chunk_id,),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None
        except Exception as exc:
            raise IndexingError(
                f"Failed to look up chunk '{chunk_id}' in SQLite FTS5: {exc}"
            ) from exc

    def get_chunks_by_ids(self, chunk_ids: Sequence[str]) -> dict[str, FTSChunkRecord]:
        """Batch lookup helper returning {chunk_id: FTSChunkRecord} for matching IDs."""
        unique_ids = list(dict.fromkeys(cid for cid in chunk_ids if cid))
        if not unique_ids:
            return {}

        conn = self._require_conn()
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
                    record = self._row_to_record(row)
                    records[record.chunk_id] = record
        except Exception as exc:
            raise IndexingError(f"Failed batch chunk lookup in SQLite FTS5: {exc}") from exc

        return records

    def count(self) -> int:
        """Return total number of rows currently stored in chunks_fts."""
        conn = self._require_conn()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM chunks_fts").fetchone()
            return int(row["cnt"]) if row is not None else 0
        except Exception as exc:
            raise IndexingError(f"Failed to count rows in SQLite FTS5: {exc}") from exc


class HybridIndexer:
    """Coordinated writer updating Qdrant vectors and SQLite FTS5 chunks together."""

    def __init__(
        self,
        *,
        embedder: Embedder,
        qdrant: QdrantIndexWriter,
        fts: FTSIndexWriter,
    ) -> None:
        self.embedder = embedder
        self.qdrant = qdrant
        self.fts = fts

    @classmethod
    def from_settings(
        cls,
        settings: RetrievalSettings | None = None,
        *,
        embedder: Embedder | None = None,
    ) -> HybridIndexer:
        """Construct a HybridIndexer using paths and model config from RetrievalSettings."""
        cfg = settings or load_retrieval_settings()
        resolved_embedder = embedder or SentenceTransformerEmbedder(settings=cfg)
        qdrant = QdrantIndexWriter(
            qdrant_path=cfg.resolve_path(cfg.qdrant_path),
            collection_name=cfg.qdrant_collection,
            settings=cfg,
        )
        try:
            fts = FTSIndexWriter(
                db_path=cfg.resolve_path(cfg.fts_sqlite_path),
                settings=cfg,
            )
        except Exception:
            qdrant.close()
            raise
        return cls(embedder=resolved_embedder, qdrant=qdrant, fts=fts)

    def __enter__(self) -> HybridIndexer:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Cleanly close both Qdrant and SQLite FTS5 writers."""
        try:
            self.qdrant.close()
        finally:
            self.fts.close()

    def delete_source(self, source_id: str) -> None:
        """Remove all stale chunks for source_id from both Qdrant and FTS5."""
        self.qdrant.delete_source(source_id)
        self.fts.delete_source(source_id)

    def index_chunks(
        self,
        chunks: Sequence[Chunk],
        *,
        replace_source_ids: Sequence[str] | None = None,
    ) -> int:
        """Delete stale source chunks if requested, then embed and upsert chunks."""
        if replace_source_ids:
            for source_id in dict.fromkeys(replace_source_ids):
                self.delete_source(source_id)

        if not chunks:
            return 0

        texts = [chunk.text for chunk in chunks]
        try:
            vectors = self.embedder.embed_texts(texts)
        except EmbeddingError:
            raise
        except Exception as exc:
            raise IndexingError(f"Failed to compute chunk embeddings: {exc}") from exc

        self.qdrant.upsert_chunks(chunks, vectors)
        self.fts.upsert_chunks(chunks)
        return len(chunks)
