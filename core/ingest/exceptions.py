"""Ingestion and retrieval configuration exception hierarchy."""

from __future__ import annotations


class IngestError(Exception):
    """Base exception for all document ingestion errors."""


class IngestConfigurationError(IngestError):
    """Raised when ingestion or retrieval configuration is missing or invalid."""


class SourceDetectionError(IngestError):
    """Raised when scanning or inspecting raw source files fails."""


class DocumentParseError(IngestError):
    """Raised when a source document cannot be opened or parsed."""


class UnsupportedFormatError(IngestError):
    """Raised when a file has an unsupported or unrecognized format."""


class ChunkingError(IngestError):
    """Raised when splitting parsed content into chunks fails."""


class EmbeddingError(IngestError):
    """Raised when generating vector embeddings fails."""


class IndexingError(IngestError):
    """Raised when writing or updating Qdrant or SQLite FTS indexes fails."""


class ManifestError(IngestError):
    """Raised when reading or updating the ingestion manifest fails."""
