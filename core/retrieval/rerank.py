"""Cross-encoder reranking interface and lazy BAAI/bge-reranker-base wrapper."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol, runtime_checkable

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.retrieval.models import RerankError, RetrievedChunk


@runtime_checkable
class Reranker(Protocol):
    """Protocol for second-stage passage rerankers."""

    def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
    ) -> list[RetrievedChunk]:
        """Score and sort candidate chunks for relevance to query."""
        ...


def _coerce_scores(raw_scores: Any, expected_count: int) -> list[float]:
    if hasattr(raw_scores, "tolist"):
        raw_scores = raw_scores.tolist()
    if not isinstance(raw_scores, Sequence) or isinstance(raw_scores, (str, bytes)):
        raise RerankError(
            f"Expected sequence of rerank scores, got {type(raw_scores).__name__}"
        )
    if len(raw_scores) != expected_count:
        raise RerankError(
            f"Rerank score count mismatch: expected {expected_count}, got {len(raw_scores)}"
        )
    try:
        return [float(val) for val in raw_scores]
    except (TypeError, ValueError) as exc:
        raise RerankError(f"Non-numeric reranker score encountered: {exc}") from exc


class CrossEncoderReranker:
    """Lazy-loading CrossEncoder reranker wrapping settings.reranker_model."""

    def __init__(
        self,
        model_name: str | None = None,
        *,
        batch_size: int = 32,
        device: str | None = None,
        settings: RetrievalSettings | None = None,
        model_loader: Callable[[str], Any] | None = None,
    ) -> None:
        if model_name is None:
            cfg = settings or load_retrieval_settings()
            resolved_model = cfg.reranker_model
        else:
            resolved_model = model_name

        cleaned_model = resolved_model.strip()
        if not cleaned_model:
            raise RerankError("reranker_model must not be empty")
        if batch_size < 1:
            raise RerankError("reranker batch_size must be >= 1")

        self.model_name: str = cleaned_model
        self.batch_size: int = batch_size
        self.device: str | None = device
        self._model_loader = model_loader
        self._model: Any = None

    @property
    def is_loaded(self) -> bool:
        """Return True once the underlying CrossEncoder model has been loaded."""
        return self._model is not None

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model

        try:
            if self._model_loader is not None:
                model = self._model_loader(self.model_name)
            else:
                from sentence_transformers import CrossEncoder

                kwargs: dict[str, Any] = {}
                if self.device is not None:
                    kwargs["device"] = self.device
                model = CrossEncoder(self.model_name, **kwargs)
        except RerankError:
            raise
        except Exception as exc:
            raise RerankError(
                f"Failed to load reranker model '{self.model_name}': {exc}"
            ) from exc

        if model is None or not hasattr(model, "predict"):
            raise RerankError(
                f"Loaded reranker model '{self.model_name}' does not provide a predict() method"
            )

        self._model = model
        return self._model

    def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
    ) -> list[RetrievedChunk]:
        """Score (query, chunk.text) pairs and return chunks ordered by rerank_score."""
        if top_k is not None and top_k < 1:
            raise RerankError("top_k must be >= 1")
        if not chunks:
            return []
        if not isinstance(query, str) or not query.strip():
            raise RerankError("Query text must be a non-empty string for reranking")

        model = self._load_model()
        pairs = [(query, chunk.text) for chunk in chunks]
        try:
            try:
                raw_scores = model.predict(
                    pairs,
                    batch_size=self.batch_size,
                    show_progress_bar=False,
                )
            except TypeError:
                raw_scores = model.predict(pairs)
            scores = _coerce_scores(raw_scores, len(chunks))
        except RerankError:
            raise
        except Exception as exc:
            raise RerankError(
                f"Failed to rerank {len(chunks)} chunk(s) with '{self.model_name}': {exc}"
            ) from exc

        scored = [
            chunk.model_copy(update={"score": score, "rerank_score": score})
            for chunk, score in zip(chunks, scores, strict=True)
        ]
        scored.sort(key=lambda item: (-item.score, item.chunk_id))
        if top_k is not None:
            return scored[:top_k]
        return scored


def apply_reranker(
    query: str,
    chunks: Sequence[RetrievedChunk],
    *,
    settings: RetrievalSettings | None = None,
    reranker: Reranker | None = None,
    top_k: int | None = None,
) -> list[RetrievedChunk]:
    """Run reranking only when settings.rerank is True; otherwise slice cleanly."""
    cfg = settings or load_retrieval_settings()
    items = list(chunks)
    if not items:
        return []
    if not cfg.rerank:
        return items[:top_k] if top_k is not None else items

    active_reranker = reranker or CrossEncoderReranker(settings=cfg)
    return active_reranker.rerank(query, items, top_k=top_k)
