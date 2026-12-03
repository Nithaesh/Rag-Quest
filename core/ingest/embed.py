"""Embedding protocol and lazy SentenceTransformer wrapper for RagQuest."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from typing import Any, Protocol, runtime_checkable

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.exceptions import EmbeddingError


@runtime_checkable
class Embedder(Protocol):
    """Protocol for dense text and query embedding providers."""

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode a sequence of passage texts into L2-normalized embedding vectors."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Encode a single query string into an L2-normalized embedding vector."""
        ...


def l2_normalize_vector(vector: Sequence[float]) -> list[float]:
    """Return an L2-normalized copy of vector as Python floats."""
    values = [float(x) for x in vector]
    if not values:
        raise EmbeddingError("Cannot normalize an empty embedding vector")

    norm = math.sqrt(sum(val * val for val in values))
    if norm <= 0.0:
        return [0.0] * len(values)
    return [val / norm for val in values]


def _coerce_batch_vectors(raw_output: Any, expected_count: int) -> list[list[float]]:
    """Convert model encode output (ndarray, tensor, or nested sequences) into float lists."""
    if hasattr(raw_output, "tolist"):
        raw_output = raw_output.tolist()

    if not isinstance(raw_output, Sequence) or isinstance(raw_output, (str, bytes)):
        raise EmbeddingError(
            f"Expected sequence of embedding vectors, got {type(raw_output).__name__}"
        )

    if len(raw_output) != expected_count:
        raise EmbeddingError(
            f"Embedding count mismatch: expected {expected_count}, got {len(raw_output)}"
        )

    vectors: list[list[float]] = []
    for row in raw_output:
        row_seq = row.tolist() if hasattr(row, "tolist") else row
        if not isinstance(row_seq, Sequence) or isinstance(row_seq, (str, bytes)):
            raise EmbeddingError(f"Expected 1D vector per text, got {type(row_seq).__name__}")
        vectors.append(l2_normalize_vector(row_seq))
    return vectors


class SentenceTransformerEmbedder:
    """Lazy-loading, batched, L2-normalized SentenceTransformer embedder."""

    def __init__(
        self,
        model_name: str | None = None,
        *,
        batch_size: int | None = None,
        device: str | None = None,
        settings: RetrievalSettings | None = None,
        model_loader: Callable[[str], Any] | None = None,
    ) -> None:
        if model_name is None or batch_size is None:
            cfg = settings or load_retrieval_settings()
            resolved_model = model_name if model_name is not None else cfg.embedding_model_name
            resolved_batch = batch_size if batch_size is not None else cfg.embedding_batch_size
        else:
            resolved_model = model_name
            resolved_batch = batch_size

        cleaned_model = resolved_model.strip()
        if not cleaned_model:
            raise EmbeddingError("embedding model_name must not be empty")
        if resolved_batch < 1:
            raise EmbeddingError("embedding batch_size must be >= 1")

        self.model_name: str = cleaned_model
        self.batch_size: int = resolved_batch
        self.device: str | None = device
        self._model_loader = model_loader
        self._model: Any = None
        self._model_lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        """Return True once the underlying SentenceTransformer model has been loaded."""
        return self._model is not None

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model

        with self._model_lock:
            if self._model is not None:
                return self._model

            try:
                if self._model_loader is not None:
                    model = self._model_loader(self.model_name)
                else:
                    from sentence_transformers import SentenceTransformer

                    kwargs: dict[str, Any] = {}
                    if self.device is not None:
                        kwargs["device"] = self.device
                    model = SentenceTransformer(self.model_name, **kwargs)
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError(
                    f"Failed to load embedding model '{self.model_name}': {exc}"
                ) from exc

            if model is None or not hasattr(model, "encode"):
                raise EmbeddingError(
                    f"Loaded embedding model '{self.model_name}' does not provide an encode() method"
                )

            self._model = model
            return self._model

    def _encode_batch(self, model: Any, batch: list[str]) -> list[list[float]]:
        try:
            try:
                raw = model.encode(
                    batch,
                    batch_size=self.batch_size,
                    normalize_embeddings=True,
                    convert_to_numpy=True,
                    show_progress_bar=False,
                )
            except TypeError:
                # Allow lightweight/custom model wrappers with minimal encode(texts) signatures.
                raw = model.encode(batch)
            return _coerce_batch_vectors(raw, len(batch))
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(
                f"Failed to encode batch of {len(batch)} text(s) with '{self.model_name}': {exc}"
            ) from exc

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode passage texts in configured batches into L2-normalized vectors."""
        if not texts:
            return []

        text_list = list(texts)
        model = self._load_model()
        vectors: list[list[float]] = []
        for start in range(0, len(text_list), self.batch_size):
            batch = text_list[start : start + self.batch_size]
            vectors.extend(self._encode_batch(model, batch))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """Encode a single non-empty query string into an L2-normalized vector."""
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingError("Query text must be a non-empty string")
        return self.embed_texts([text])[0]


_SHARED_EMBEDDERS: dict[tuple[Any, ...], Embedder] = {}
_SHARED_EMBEDDERS_LOCK = threading.Lock()


def get_shared_embedder(
    settings: RetrievalSettings | None = None,
    *,
    embedder_factory: Callable[..., Embedder] | None = None,
) -> Embedder:
    """Return a process-wide embedder for the configured model and batch size.

    Every tool invocation used to construct a fresh ``HybridRetriever`` and a
    fresh ``SentenceTransformerEmbedder``, which meant BGE weights were reloaded
    repeatedly. Sharing the embedder instance preserves the exact model and
    encoding settings while loading weights only once.
    """
    cfg = settings or load_retrieval_settings()
    factory = embedder_factory or SentenceTransformerEmbedder
    key = (cfg.embedding_model_name, cfg.embedding_batch_size, factory)
    with _SHARED_EMBEDDERS_LOCK:
        cached = _SHARED_EMBEDDERS.get(key)
        if cached is None:
            cached = factory(settings=cfg)
            _SHARED_EMBEDDERS[key] = cached
        return cached


def clear_shared_embedders() -> None:
    """Clear the process-wide embedder cache (intended for tests and reloads)."""
    with _SHARED_EMBEDDERS_LOCK:
        _SHARED_EMBEDDERS.clear()
