"""Configuration loading and validation for ingestion and retrieval."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.ingest.exceptions import IngestConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "retrieval.yaml"


def _load_yaml_defaults(config_path: Path) -> dict[str, Any]:
    """Read optional YAML configuration and flatten it to RetrievalSettings field names."""
    if not config_path.exists():
        return {}

    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise IngestConfigurationError(f"Invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise IngestConfigurationError(f"Expected mapping at root of {config_path}")

    mapped: dict[str, Any] = {}

    if "raw_data_dir" in raw:
        mapped["raw_data_dir"] = raw["raw_data_dir"]

    chunking = raw.get("chunking")
    if chunking is not None:
        if not isinstance(chunking, dict):
            raise IngestConfigurationError(f"Expected mapping for 'chunking' in {config_path}")
        for key in ("chunk_size_tokens", "chunk_overlap_tokens", "slack_context_window"):
            if key in chunking:
                mapped[key] = chunking[key]

    embeddings = raw.get("embeddings")
    if embeddings is not None:
        if not isinstance(embeddings, dict):
            raise IngestConfigurationError(f"Expected mapping for 'embeddings' in {config_path}")
        if "model_name" in embeddings:
            mapped["embedding_model_name"] = embeddings["model_name"]
        if "batch_size" in embeddings:
            mapped["embedding_batch_size"] = embeddings["batch_size"]

    storage = raw.get("storage")
    if storage is not None:
        if not isinstance(storage, dict):
            raise IngestConfigurationError(f"Expected mapping for 'storage' in {config_path}")
        for key in (
            "raw_data_dir",
            "qdrant_path",
            "qdrant_collection",
            "fts_sqlite_path",
            "manifest_path",
        ):
            if key in storage:
                mapped[key] = storage[key]

    retrieval = raw.get("retrieval")
    if retrieval is not None:
        if not isinstance(retrieval, dict):
            raise IngestConfigurationError(f"Expected mapping for 'retrieval' in {config_path}")
        for key in (
            "dense_top_k",
            "sparse_top_k",
            "rrf_k",
            "final_top_k",
            "rerank",
            "reranker_model",
        ):
            if key in retrieval:
                mapped[key] = retrieval[key]

    return mapped


class RetrievalSettings(BaseSettings):
    """Validated ingestion and retrieval settings from YAML and RETRIEVAL_* env vars."""

    model_config = SettingsConfigDict(
        env_prefix="RETRIEVAL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Input data root
    raw_data_dir: str = "data/raw"

    # Chunking defaults
    chunk_size_tokens: int = Field(default=500, ge=1)
    chunk_overlap_tokens: int = Field(default=80, ge=0)
    slack_context_window: int = Field(default=2, ge=0)

    # Embedding defaults
    embedding_model_name: str = "BAAI/bge-small-en-v1.5"
    embedding_batch_size: int = Field(default=32, ge=1)

    # Storage paths and identifiers
    qdrant_path: str = "data/store/qdrant"
    qdrant_collection: str = "chunks"
    fts_sqlite_path: str = "data/store/fts.sqlite"
    manifest_path: str = "data/store/manifest.json"

    # Hybrid retrieval and reranking defaults
    dense_top_k: int = Field(default=30, ge=1)
    sparse_top_k: int = Field(default=30, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    final_top_k: int = Field(default=8, ge=1)
    rerank: bool = False
    reranker_model: str = "BAAI/bge-reranker-base"

    @field_validator(
        "raw_data_dir",
        "embedding_model_name",
        "qdrant_path",
        "qdrant_collection",
        "fts_sqlite_path",
        "manifest_path",
        "reranker_model",
    )
    @classmethod
    def _require_non_empty_string(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Configuration string value must not be empty")
        return stripped

    @model_validator(mode="after")
    def _validate_chunking_bounds(self) -> RetrievalSettings:
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("chunk_overlap_tokens must be strictly less than chunk_size_tokens")
        return self

    def resolve_path(self, path_value: str | Path, base_dir: Path | None = None) -> Path:
        """Resolve a configured path relative to base_dir (defaults to repository root)."""
        candidate = Path(path_value)
        if candidate.is_absolute():
            return candidate
        root = base_dir if base_dir is not None else PROJECT_ROOT
        return (root / candidate).resolve()


def load_retrieval_settings(
    config_path: Path | None = None,
    *,
    load_env_file: bool = True,
) -> RetrievalSettings:
    """Load RetrievalSettings combining YAML defaults, .env, and RETRIEVAL_* env vars."""
    if load_env_file:
        # Never override variables already exported in the shell
        load_dotenv(override=False)

    yaml_defaults = _load_yaml_defaults(config_path or DEFAULT_CONFIG_PATH)
    try:
        # Environment variables and .env take precedence over YAML defaults.
        env_file_arg: str | None = ".env" if load_env_file else None
        settings_from_env = RetrievalSettings(_env_file=env_file_arg)
        explicit_env_fields = settings_from_env.model_fields_set
        merged_overrides = {
            k: v for k, v in yaml_defaults.items() if k not in explicit_env_fields
        }
        return RetrievalSettings(_env_file=env_file_arg, **merged_overrides)
    except IngestConfigurationError:
        raise
    except Exception as exc:
        raise IngestConfigurationError(f"Invalid retrieval configuration: {exc}") from exc
