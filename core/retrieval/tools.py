"""Hybrid retrieval pipeline and team contract tools (search_documents, search_comms)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.embed import Embedder
from core.ingest.manifest import ManifestStore
from core.retrieval.bm25 import BM25Retriever
from core.retrieval.dense import DenseRetriever
from core.retrieval.fusion import reciprocal_rank_fusion
from core.retrieval.models import (
    COMMS_SOURCE_TYPES,
    DOC_SOURCE_TYPES,
    DenseSearchError,
    RetrievalError,
    RetrievedChunk,
)
from core.retrieval.query_transform import rewrite_query
from core.retrieval.rerank import Reranker, apply_reranker

logger = logging.getLogger(__name__)

_DOC_LIKE_TYPES: frozenset[str] = frozenset({"DOC", "PDF", "DOCX", "MARKDOWN", "TEXT", "MD", "TXT"})

try:
    from packages.contracts import Evidence, ToolResult, cite  # type: ignore[import-not-found]
except ImportError:
    try:
        from core.contracts import Evidence, ToolResult, cite  # type: ignore[import-not-found]
    except ImportError:

        def cite(source_type: str, source_ref: str, locator: str = "") -> str:
            """Format a canonical RagQuest citation string for the given source."""
            from core.agents.tool_models import sanitize_doc_locator

            st = (source_type or "").strip().upper()
            ref = (source_ref or "").strip()
            loc = sanitize_doc_locator(locator) if st in _DOC_LIKE_TYPES else (locator or "").strip()

            if st in _DOC_LIKE_TYPES:
                return f"[DOC: {ref}#{loc}]" if loc else f"[DOC: {ref}]"
            if st in {"SQL", "LOG"}:
                return f"[{st}: {ref}:{loc}]" if loc else f"[{st}: {ref}]"
            if st in {"EMAIL", "SLACK"}:
                return f"[{st}: {ref}]"
            return f"[{st}: {ref}#{loc}]" if loc else f"[{st}: {ref}]"

        class Evidence(BaseModel):
            """Canonical CTO Evidence contract model."""

            evidence_id: str
            source_type: str
            source_ref: str
            locator: str = ""
            citation: str = ""
            text: str
            timestamp: str | None = None
            entities: list[str] = Field(default_factory=list)
            score: float = 0.0
            metadata: dict[str, Any] = Field(default_factory=dict)

        class ToolResult(BaseModel):
            """Canonical CTO ToolResult contract model."""

            tool: str
            ok: bool
            evidence: list[Evidence] = Field(default_factory=list)
            data: Any = None
            sql: str | None = None
            error: str | None = None


def _canonical_evidence_source_type(raw_source_type: str) -> str:
    upper = (raw_source_type or "").strip().upper()
    if upper in _DOC_LIKE_TYPES:
        return "DOC"
    return upper


def _manifest_kind_to_source_type(source_kind: str) -> str:
    lowered = (source_kind or "").strip().lower()
    if lowered == "email":
        return "EMAIL"
    if lowered == "slack":
        return "SLACK"
    if lowered in {"pdf", "docx", "markdown", "text", "doc"}:
        return "DOC"
    return lowered.upper() or "UNKNOWN"


_SLACK_LOOKUPS_CACHE: tuple[dict[str, str], dict[str, str]] | None = None


def _load_slack_lookups() -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(channel_id_to_name, user_id_to_name)`` from ``channels.json`` and ``users.json``."""
    global _SLACK_LOOKUPS_CACHE
    if _SLACK_LOOKUPS_CACHE is not None:
        return _SLACK_LOOKUPS_CACHE
    import json
    import os
    from pathlib import Path

    ch_map: dict[str, str] = {}
    u_map: dict[str, str] = {}
    roots = [
        Path(os.getenv("MWI_DATASET_DIR", "data/raw")),
        Path("data/raw"),
    ]
    for root in roots:
        if not root.is_dir():
            continue
        for ch_path in root.rglob("channels.json"):
            try:
                rows = json.loads(ch_path.read_text(encoding="utf-8-sig"))
                if isinstance(rows, list):
                    for r in rows:
                        if isinstance(r, dict) and r.get("channel_id") and r.get("name"):
                            name = str(r["name"]).strip()
                            ch_map[str(r["channel_id"]).strip()] = name if name.startswith("#") else f"#{name}"
            except Exception:
                pass
        for u_path in root.rglob("users.json"):
            try:
                rows = json.loads(u_path.read_text(encoding="utf-8-sig"))
                if isinstance(rows, list):
                    for r in rows:
                        if isinstance(r, dict) and r.get("user_id"):
                            uname = str(r.get("display_name") or r.get("real_name") or r.get("name") or "").strip()
                            if uname:
                                u_map[str(r["user_id"]).strip()] = uname
            except Exception:
                pass
        if ch_map or u_map:
            break
    _SLACK_LOOKUPS_CACHE = (ch_map, u_map)
    return _SLACK_LOOKUPS_CACHE


def _resolve_slack_ids_in_text(text: str, meta: dict[str, Any]) -> str:
    """Replace raw channel/user IDs like ``#CH-06`` / ``U-005`` with names from metadata/JSON."""
    import re

    ch_map, u_map = _load_slack_lookups()
    out = text
    ch_id = str(meta.get("channel_id") or "").strip()
    ch_name = str(meta.get("channel_name") or ch_map.get(ch_id) or "").strip()
    if ch_id and ch_name:
        if not ch_name.startswith("#"):
            ch_name = f"#{ch_name}"
        out = out.replace(f"#{ch_id}", ch_name).replace(ch_id, ch_name)
    for cid, cname in ch_map.items():
        if f"#{cid}" in out:
            out = out.replace(f"#{cid}", cname)

    u_id = str(meta.get("user_id") or "").strip()
    u_name = str(meta.get("user_name") or u_map.get(u_id) or "").strip()
    if u_id and u_name and u_name != u_id:
        out = re.sub(rf"\b{re.escape(u_id)}\b", u_name, out)
    for uid, uname in u_map.items():
        if uid in out and uname != uid:
            out = re.sub(rf"\b{re.escape(uid)}\b", uname, out)
    return out


def _chunk_to_evidence(chunk: RetrievedChunk, *, canonical_source_type: str) -> Evidence:
    raw_entities = chunk.metadata.get("entities")
    entities = (
        [str(item) for item in raw_entities if item is not None]
        if isinstance(raw_entities, list)
        else []
    )
    meta = dict(chunk.metadata)
    meta.setdefault("chunk_id", chunk.chunk_id)
    if chunk.source_id:
        meta.setdefault("source_id", chunk.source_id)
    if chunk.source_type and chunk.source_type != canonical_source_type:
        meta.setdefault("source_format", chunk.source_type)
    if chunk.dense_rank is not None:
        meta["dense_rank"] = chunk.dense_rank
    if chunk.sparse_rank is not None:
        meta["sparse_rank"] = chunk.sparse_rank
    if chunk.rrf_score is not None:
        meta["rrf_score"] = chunk.rrf_score
    if chunk.rerank_score is not None:
        meta["rerank_score"] = chunk.rerank_score

    eff_locator = chunk.locator
    if canonical_source_type == "DOC" and not (eff_locator or "").strip():
        sec_idx = meta.get("section_index")
        eff_locator = f"s{sec_idx}" if sec_idx else f"s{int(meta.get('chunk_index', 0)) + 1}"

    eff_text = chunk.text
    if canonical_source_type == "SLACK":
        if meta.get("anchor_text"):
            eff_text = str(meta["anchor_text"])
        elif "\n" in chunk.text:
            lines = [ln for ln in chunk.text.splitlines() if ln.strip()]
            ts_tok = str(chunk.timestamp or "")
            user_tok = str(meta.get("user_name") or "")
            anchor_ln = next(
                (ln for ln in lines if (ts_tok and ts_tok in ln) and (not user_tok or user_tok in ln)),
                lines[len(lines) // 2] if lines else chunk.text,
            )
            ctx_lines = [ln for ln in lines if ln != anchor_ln]
            eff_text = anchor_ln
            if ctx_lines:
                meta.setdefault("context", "\n".join(_resolve_slack_ids_in_text(ln, meta) for ln in ctx_lines))
        eff_text = _resolve_slack_ids_in_text(eff_text, meta)

    return Evidence(
        evidence_id=chunk.chunk_id,
        source_type=canonical_source_type,
        source_ref=chunk.source_ref,
        locator=eff_locator,
        citation=cite(canonical_source_type, chunk.source_ref, eff_locator),
        text=eff_text,
        timestamp=chunk.timestamp,
        entities=entities,
        score=float(chunk.score),
        metadata=meta,
    )


class HybridRetriever:
    """End-to-end hybrid retriever: query rewrite -> dense + BM25 -> RRF -> rerank."""

    def __init__(
        self,
        *,
        settings: RetrievalSettings | None = None,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        llm: Any | None = None,
        enable_query_rewrite: bool = False,
    ) -> None:
        self.settings = settings or load_retrieval_settings()
        self.embedder = embedder
        self.reranker = reranker
        self.llm = llm
        self.enable_query_rewrite = enable_query_rewrite

        self.dense = DenseRetriever(settings=self.settings, embedder=self.embedder)
        self.sparse = BM25Retriever(settings=self.settings)

    def retrieve(
        self,
        query: str,
        *,
        k: int | None = None,
        filters: dict[str, Any] | None = None,
        allowed_source_types: Sequence[str] | None = None,
    ) -> tuple[list[RetrievedChunk], list[str], int]:
        """Execute hybrid retrieval and return (final_chunks, query_variants, candidate_count)."""
        if not isinstance(query, str) or not query.strip():
            raise RetrievalError("Query must be a non-empty string.")

        final_k = self.settings.final_top_k if k is None else k
        if final_k < 1:
            raise RetrievalError("k must be >= 1.")

        should_rewrite = (
            self.enable_query_rewrite
            and len(query.split()) >= 5
            and not re.search(r"\b[A-Z]{2,6}-\d{2,}|s3://|\b(?:\d{1,3}\.){3}\d{1,3}\b", query)
        )
        if should_rewrite:
            variants = rewrite_query(query, llm=self.llm)
        else:
            variants = [query.strip()]
        if not variants:
            variants = [query.strip()]

        from concurrent.futures import ThreadPoolExecutor

        ranked_lists: list[list[RetrievedChunk]] = []
        weights: list[float] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            for idx, variant in enumerate(variants):
                weight = 1.0 if idx == 0 else 0.8
                dense_fut = pool.submit(
                    self.dense.search,
                    variant,
                    top_k=self.settings.dense_top_k,
                    filters=filters,
                    allowed_source_types=allowed_source_types,
                )
                sparse_fut = pool.submit(
                    self.sparse.search,
                    variant,
                    top_k=self.settings.sparse_top_k,
                    filters=filters,
                    allowed_source_types=allowed_source_types,
                )
                try:
                    dense_hits = dense_fut.result()
                except DenseSearchError as exc:
                    logger.warning("Dense search unavailable, using sparse BM25 fallback: %s", exc)
                    dense_hits = []
                sparse_hits = sparse_fut.result()
                if dense_hits:
                    ranked_lists.append(dense_hits)
                    weights.append(weight)
                if sparse_hits:
                    ranked_lists.append(sparse_hits)
                    weights.append(weight)

        if not ranked_lists:
            return [], variants, 0

        candidate_limit = max(final_k, self.settings.dense_top_k, self.settings.sparse_top_k)
        fused = reciprocal_rank_fusion(
            ranked_lists,
            rrf_k=self.settings.rrf_k,
            top_k=candidate_limit if self.settings.rerank else final_k,
            weights=weights,
        )
        final_hits = apply_reranker(
            variants[0],
            fused,
            settings=self.settings,
            reranker=self.reranker,
            top_k=final_k,
        )
        return final_hits, variants, len(fused)


def _run_scoped_tool(
    tool_name: str,
    query: str,
    *,
    k: int,
    filters: dict[str, Any] | None,
    allowed_source_types: Sequence[str],
    force_doc_source_type: bool = False,
) -> ToolResult:
    try:
        retriever = HybridRetriever()
        hits, variants, candidate_count = retriever.retrieve(
            query,
            k=k,
            filters=filters,
            allowed_source_types=allowed_source_types,
        )
        evidence_list = []
        for hit in hits:
            ev_type = (
                "DOC" if force_doc_source_type else _canonical_evidence_source_type(hit.source_type)
            )
            evidence_list.append(_chunk_to_evidence(hit, canonical_source_type=ev_type))
        return ToolResult(
            tool=tool_name,
            ok=True,
            evidence=evidence_list,
            data={
                "query": query,
                "queries_executed": variants,
                "total_candidates": candidate_count,
                "returned": len(evidence_list),
            },
        )
    except Exception as exc:
        logger.exception("Tool '%s' failed cleanly: %s", tool_name, exc)
        return ToolResult(tool=tool_name, ok=False, evidence=[], error=str(exc))


def search_documents(
    query: str,
    k: int = 8,
    filters: dict[str, Any] | None = None,
) -> ToolResult:
    """Search unstructured documents (PDF, DOCX, Markdown, text) via hybrid retrieval."""
    return _run_scoped_tool(
        "search_documents",
        query,
        k=k,
        filters=filters,
        allowed_source_types=DOC_SOURCE_TYPES,
        force_doc_source_type=True,
    )


def _duckdb_email_fallback(query: str, limit: int = 8) -> list[Evidence]:
    """Query DuckDB ``emails`` table when present and hybrid comms retrieval returned no emails."""
    import os
    from pathlib import Path

    duck_path = Path(
        os.getenv("MWI_DUCKDB_PATH") or Path(os.getenv("MWI_STORE_DIR", "data/store")) / "mwi.duckdb"
    )
    if not duck_path.is_file():
        return []
    try:
        import duckdb

        with duckdb.connect(str(duck_path), read_only=True) as conn:
            tables = {r[0].lower() for r in conn.execute("SHOW TABLES").fetchall()}
            if "emails" not in tables:
                return []
            cols = [r[1].lower() for r in conn.execute("PRAGMA table_info('emails')").fetchall()]
            id_col = next((c for c in ("email_id", "id", "message_id") if c in cols), cols[0])
            searchable = [c for c in cols if c in ("email_id", "id", "sender", "from_addr", "recipients", "subject", "body", "text")]
            if not searchable:
                return []
            like_clause = " OR ".join(f"CAST({c} AS VARCHAR) ILIKE ?" for c in searchable)
            params = [f"%{query.strip()}%"] * len(searchable)
            rows = conn.execute(
                f"SELECT * FROM emails WHERE {like_clause} LIMIT ?",
                [*params, limit],
            ).fetchall()
            out: list[Evidence] = []
            for idx, row in enumerate(rows, start=1):
                rec = dict(zip(cols, row))
                eid_val = str(rec.get(id_col) or f"EM-{idx}")
                cit = cite("EMAIL", eid_val)
                body = ", ".join(f"{k}={v}" for k, v in rec.items() if v is not None)
                out.append(
                    Evidence(
                        evidence_id=f"duckdb-email-{eid_val}",
                        source_type="EMAIL",
                        source_ref=eid_val,
                        locator="",
                        citation=cit,
                        text=body,
                        timestamp=str(rec.get("timestamp") or rec.get("sent_at") or "") or None,
                        score=0.85,
                        metadata={"tool": "search_comms", "fallback": "duckdb_emails"},
                    )
                )
            return out
    except Exception:
        return []


def _expand_comms_threads(existing: list[Evidence], settings: RetrievalSettings) -> list[Evidence]:
    """Include sibling messages in the same Slack/email thread from ``fts.sqlite``."""
    import json
    import sqlite3

    fts_path = settings.resolve_path(settings.fts_sqlite_path)
    if not fts_path.is_file():
        return existing
    thread_ids = {
        str(ev.metadata.get("thread_id") or "").strip()
        for ev in existing
        if ev.metadata.get("thread_id")
    }
    if not thread_ids:
        return existing

    seen_cits = {ev.citation for ev in existing}
    added: list[Evidence] = []
    try:
        with sqlite3.connect(f"file:{fts_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT chunk_id, source_id, text, source_type, source_ref, locator, timestamp, metadata_json "
                "FROM chunks_fts WHERE source_type IN ('SLACK', 'EMAIL')"
            ).fetchall()
            for r in rows:
                meta = json.loads(r["metadata_json"] or "{}") if r["metadata_json"] else {}
                tid = str(meta.get("thread_id") or "").strip()
                if not tid or tid not in thread_ids:
                    continue
                st = str(r["source_type"] or "SLACK").upper()
                cit = cite(st, str(r["source_ref"] or ""), str(r["locator"] or ""))
                if cit in seen_cits:
                    continue
                seen_cits.add(cit)
                txt = str(r["text"] or "")
                if st == "SLACK":
                    txt = _resolve_slack_ids_in_text(txt, meta)
                added.append(
                    Evidence(
                        evidence_id=str(r["chunk_id"]),
                        source_type=st,
                        source_ref=str(r["source_ref"] or ""),
                        locator=str(r["locator"] or ""),
                        citation=cit,
                        text=txt,
                        timestamp=r["timestamp"],
                        score=0.75,
                        metadata=meta,
                    )
                )
    except Exception:
        return existing
    return [*existing, *added[:20]]


def search_comms(
    query: str,
    k: int = 8,
    filters: dict[str, Any] | None = None,
) -> ToolResult:
    """Search communications (EMAIL and SLACK) via hybrid retrieval."""
    res = _run_scoped_tool(
        "search_comms",
        query,
        k=k,
        filters=filters,
        allowed_source_types=COMMS_SOURCE_TYPES,
        force_doc_source_type=False,
    )
    has_email = any(str(ev.source_type or "").upper() == "EMAIL" for ev in res.evidence)
    if not has_email and (not filters or str(filters.get("source_type", "")).upper() in {"", "EMAIL"}):
        email_hits = _duckdb_email_fallback(query, limit=k)
        if email_hits:
            res = res.model_copy(update={"evidence": [*res.evidence, *email_hits]})
    if res.evidence and (not filters):
        expanded = _expand_comms_threads(list(res.evidence), load_retrieval_settings())
        if len(expanded) > len(res.evidence):
            res = res.model_copy(update={"evidence": expanded})
    return res


def get_source_catalog() -> list[dict[str, Any]]:
    """Return ingested source catalog entries from ManifestStore without raising."""
    try:
        settings = load_retrieval_settings()
        manifest_path = settings.resolve_path(settings.manifest_path)
        if not manifest_path.exists():
            return []
        store = ManifestStore(manifest_path=manifest_path, settings=settings)
        entries = store.list_entries()
        return [
            {
                "source_id": entry.source_id,
                "relative_path": entry.relative_path,
                "source_kind": entry.source_kind,
                "source_type": _manifest_kind_to_source_type(entry.source_kind),
                "size_bytes": entry.size_bytes,
                "chunk_count": entry.chunk_count,
                "ingested_at": entry.ingested_at,
                "sha256": entry.sha256,
                "metadata": dict(entry.metadata),
            }
            for entry in entries
        ]
    except Exception as exc:
        logger.warning("get_source_catalog() failed cleanly: %s", exc)
        return []
