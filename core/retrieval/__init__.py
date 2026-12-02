"""Public exports for RagQuest hybrid retrieval (Cycle 4)."""

from core.retrieval.bm25 import BM25Retriever, bm25_search, sanitize_fts5_query
from core.retrieval.dense import DenseRetriever, build_qdrant_filter, dense_search
from core.retrieval.fusion import fuse_hybrid, reciprocal_rank_fusion
from core.retrieval.models import (
    COMMS_SOURCE_TYPES,
    DOC_SOURCE_TYPES,
    DenseSearchError,
    QueryTransformError,
    RerankError,
    RetrievalError,
    RetrievedChunk,
    SearchFilters,
    SparseSearchError,
    normalize_filters,
)
from core.retrieval.query_transform import rewrite_query
from core.retrieval.rerank import CrossEncoderReranker, Reranker, apply_reranker
from core.retrieval.tools import (
    Evidence,
    HybridRetriever,
    ToolResult,
    cite,
    get_source_catalog,
    search_comms,
    search_documents,
)

__all__ = [
    "BM25Retriever",
    "COMMS_SOURCE_TYPES",
    "CrossEncoderReranker",
    "DOC_SOURCE_TYPES",
    "DenseRetriever",
    "DenseSearchError",
    "Evidence",
    "HybridRetriever",
    "QueryTransformError",
    "RerankError",
    "Reranker",
    "RetrievalError",
    "RetrievedChunk",
    "SearchFilters",
    "SparseSearchError",
    "ToolResult",
    "apply_reranker",
    "bm25_search",
    "build_qdrant_filter",
    "cite",
    "dense_search",
    "fuse_hybrid",
    "get_source_catalog",
    "normalize_filters",
    "reciprocal_rank_fusion",
    "rewrite_query",
    "sanitize_fts5_query",
    "search_comms",
    "search_documents",
]
