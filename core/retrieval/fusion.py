"""Reciprocal Rank Fusion (RRF) for combining dense and sparse retrieval lists."""

from __future__ import annotations

from collections.abc import Sequence

from core.retrieval.models import RetrievalError, RetrievedChunk


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[RetrievedChunk]],
    *,
    rrf_k: int = 60,
    top_k: int | None = None,
    weights: Sequence[float] | None = None,
) -> list[RetrievedChunk]:
    """Fuse multiple ranked chunk lists via Reciprocal Rank Fusion (RRF).

    Deduplicates chunks by ``chunk_id``, preserves full provenance, accumulates
    ``weight / (rrf_k + rank)`` across lists (1-based rank), and preserves the
    best per-modality ranks/scores observed on the input hits.
    """
    if rrf_k < 1:
        raise RetrievalError("rrf_k must be >= 1")
    if top_k is not None and top_k < 1:
        raise RetrievalError("top_k must be >= 1")
    if weights is not None and len(weights) != len(ranked_lists):
        raise RetrievalError(
            f"weights length ({len(weights)}) must match ranked_lists length ({len(ranked_lists)})"
        )

    effective_weights = list(weights) if weights is not None else [1.0] * len(ranked_lists)
    scores_by_id: dict[str, float] = {}
    best_rank_by_id: dict[str, int] = {}
    representative_by_id: dict[str, RetrievedChunk] = {}
    dense_ranks: dict[str, int] = {}
    sparse_ranks: dict[str, int] = {}
    dense_scores: dict[str, float] = {}
    sparse_scores: dict[str, float] = {}

    for list_idx, hits in enumerate(ranked_lists):
        weight = float(effective_weights[list_idx])
        if weight <= 0.0:
            continue

        seen_in_list: set[str] = set()
        rank = 0
        for hit in hits:
            if hit.chunk_id in seen_in_list:
                continue
            seen_in_list.add(hit.chunk_id)
            rank += 1

            scores_by_id[hit.chunk_id] = scores_by_id.get(hit.chunk_id, 0.0) + (
                weight / (rrf_k + rank)
            )
            prev_best = best_rank_by_id.get(hit.chunk_id)
            if prev_best is None or rank < prev_best:
                best_rank_by_id[hit.chunk_id] = rank

            if hit.chunk_id not in representative_by_id:
                representative_by_id[hit.chunk_id] = hit
            else:
                existing = representative_by_id[hit.chunk_id]
                merged_meta = {**hit.metadata, **existing.metadata}
                representative_by_id[hit.chunk_id] = existing.model_copy(
                    update={
                        "source_id": existing.source_id or hit.source_id,
                        "timestamp": existing.timestamp or hit.timestamp,
                        "metadata": merged_meta,
                    }
                )

            if hit.dense_rank is not None:
                prev_dr = dense_ranks.get(hit.chunk_id)
                if prev_dr is None or hit.dense_rank < prev_dr:
                    dense_ranks[hit.chunk_id] = hit.dense_rank
            if hit.dense_score is not None:
                prev_ds = dense_scores.get(hit.chunk_id)
                if prev_ds is None or hit.dense_score > prev_ds:
                    dense_scores[hit.chunk_id] = hit.dense_score

            if hit.sparse_rank is not None:
                prev_sr = sparse_ranks.get(hit.chunk_id)
                if prev_sr is None or hit.sparse_rank < prev_sr:
                    sparse_ranks[hit.chunk_id] = hit.sparse_rank
            if hit.sparse_score is not None:
                prev_ss = sparse_scores.get(hit.chunk_id)
                if prev_ss is None or hit.sparse_score > prev_ss:
                    sparse_scores[hit.chunk_id] = hit.sparse_score

    if not representative_by_id:
        return []

    sorted_ids = sorted(
        representative_by_id,
        key=lambda cid: (-scores_by_id[cid], best_rank_by_id[cid], cid),
    )
    if top_k is not None:
        sorted_ids = sorted_ids[:top_k]

    fused: list[RetrievedChunk] = []
    for cid in sorted_ids:
        rep = representative_by_id[cid]
        rrf_score = scores_by_id[cid]
        fused.append(
            rep.model_copy(
                update={
                    "score": rrf_score,
                    "rrf_score": rrf_score,
                    "dense_rank": dense_ranks.get(cid, rep.dense_rank),
                    "sparse_rank": sparse_ranks.get(cid, rep.sparse_rank),
                    "dense_score": dense_scores.get(cid, rep.dense_score),
                    "sparse_score": sparse_scores.get(cid, rep.sparse_score),
                }
            )
        )
    return fused


def fuse_hybrid(
    dense_results: Sequence[RetrievedChunk],
    sparse_results: Sequence[RetrievedChunk],
    *,
    rrf_k: int = 60,
    top_k: int | None = None,
    dense_weight: float = 1.0,
    sparse_weight: float = 1.0,
) -> list[RetrievedChunk]:
    """Convenience wrapper fusing dense and sparse result lists via RRF."""
    return reciprocal_rank_fusion(
        [dense_results, sparse_results],
        rrf_k=rrf_k,
        top_k=top_k,
        weights=[dense_weight, sparse_weight],
    )
