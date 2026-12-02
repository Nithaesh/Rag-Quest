"""Atomic JSON manifest tracking ingested source files and catalog metadata."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.detect import DetectedSource
from core.ingest.exceptions import ManifestError

MANIFEST_VERSION = 1


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as strict ISO-8601 ending in 'Z'."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ManifestEntry(BaseModel):
    """Catalog record for a single ingested raw source file."""

    model_config = ConfigDict(frozen=True)

    relative_path: str
    source_id: str
    source_kind: str
    sha256: str
    size_bytes: int = Field(default=0, ge=0)
    chunk_count: int = Field(ge=0)
    ingested_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ManifestStore:
    """Persistent, atomically written manifest keyed by POSIX relative path."""

    def __init__(
        self,
        manifest_path: Path | str | None = None,
        *,
        settings: RetrievalSettings | None = None,
    ) -> None:
        if manifest_path is not None:
            resolved = Path(manifest_path)
        else:
            cfg = settings or load_retrieval_settings()
            resolved = cfg.resolve_path(cfg.manifest_path)

        self.path: Path = resolved
        self._entries: dict[str, ManifestEntry] = self._read_from_disk()

    def _read_from_disk(self) -> dict[str, ManifestEntry]:
        if not self.path.exists():
            return {}
        if not self.path.is_file():
            raise ManifestError(f"Manifest path is not a file: {self.path}")

        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ManifestError(f"Failed to read manifest '{self.path}': {exc}") from exc

        stripped = raw_text.strip()
        if not stripped:
            return {}

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"Invalid JSON in manifest '{self.path}': {exc}") from exc

        if not isinstance(payload, dict):
            raise ManifestError(f"Expected JSON object in manifest '{self.path}'")

        raw_entries = payload.get("entries") if "entries" in payload else payload
        if not isinstance(raw_entries, dict):
            raise ManifestError(f"Expected 'entries' mapping in manifest '{self.path}'")

        parsed: dict[str, ManifestEntry] = {}
        for key, item in raw_entries.items():
            if not isinstance(item, dict):
                raise ManifestError(
                    f"Invalid manifest entry for '{key}' in '{self.path}': expected object"
                )
            candidate = {"relative_path": key, "source_id": key, **item}
            try:
                entry = ManifestEntry.model_validate(candidate)
            except ValidationError as exc:
                raise ManifestError(
                    f"Invalid manifest entry for '{key}' in '{self.path}': {exc}"
                ) from exc
            parsed[entry.relative_path] = entry
        return parsed

    def reload(self) -> dict[str, ManifestEntry]:
        """Reload entries from disk and return a shallow copy keyed by relative_path."""
        self._entries = self._read_from_disk()
        return dict(self._entries)

    def save(self) -> None:
        """Atomically persist the manifest JSON to disk via temp file + os.replace."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        document = {
            "version": MANIFEST_VERSION,
            "updated_at": utc_now_iso(),
            "entries": {
                rel: self._entries[rel].model_dump(mode="json")
                for rel in sorted(self._entries)
            },
        }
        serialized = json.dumps(document, indent=2, ensure_ascii=False, sort_keys=False) + "\n"

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        except OSError as exc:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
            raise ManifestError(f"Failed to write manifest '{self.path}': {exc}") from exc

    def get(self, relative_path: str) -> ManifestEntry | None:
        """Return the manifest entry for relative_path if recorded."""
        return self._entries.get(relative_path)

    def has_changed(self, relative_path: str, sha256: str) -> bool:
        """Return True if relative_path is untracked or its SHA-256 differs from manifest."""
        existing = self._entries.get(relative_path)
        if existing is None:
            return True
        return existing.sha256 != sha256

    def is_unchanged(self, source: DetectedSource) -> bool:
        """Return True when a DetectedSource matches the recorded SHA-256 hash."""
        return not self.has_changed(source.relative_path, source.sha256)

    def record_update(
        self,
        *,
        relative_path: str,
        sha256: str,
        source_kind: str,
        chunk_count: int,
        source_id: str | None = None,
        size_bytes: int = 0,
        ingested_at: str | None = None,
        metadata: dict[str, Any] | None = None,
        save: bool = True,
    ) -> ManifestEntry:
        """Create or replace a manifest entry and optionally persist atomically."""
        try:
            entry = ManifestEntry(
                relative_path=relative_path,
                source_id=source_id or relative_path,
                source_kind=source_kind,
                sha256=sha256,
                size_bytes=size_bytes,
                chunk_count=chunk_count,
                ingested_at=ingested_at or utc_now_iso(),
                metadata=dict(metadata) if metadata else {},
            )
        except ValidationError as exc:
            raise ManifestError(f"Invalid manifest update for '{relative_path}': {exc}") from exc

        self._entries[relative_path] = entry
        if save:
            self.save()
        return entry

    def record_source(
        self,
        source: DetectedSource,
        chunk_count: int,
        *,
        metadata: dict[str, Any] | None = None,
        save: bool = True,
    ) -> ManifestEntry:
        """Record a DetectedSource ingestion update and optionally persist atomically."""
        return self.record_update(
            relative_path=source.relative_path,
            source_id=source.source_id,
            source_kind=source.file_type,
            sha256=source.sha256,
            size_bytes=source.size_bytes,
            chunk_count=chunk_count,
            metadata=metadata,
            save=save,
        )

    def remove(self, relative_path: str, *, save: bool = True) -> bool:
        """Remove an entry by relative_path if present, returning True if removed."""
        existed = relative_path in self._entries
        if existed:
            del self._entries[relative_path]
            if save:
                self.save()
        return existed

    def list_entries(self, *, source_kind: str | None = None) -> list[ManifestEntry]:
        """Return catalog entries sorted deterministically by relative_path."""
        entries = [self._entries[key] for key in sorted(self._entries)]
        if source_kind is not None:
            target = source_kind.lower()
            entries = [entry for entry in entries if entry.source_kind.lower() == target]
        return entries

    def clear(self, *, save: bool = True) -> None:
        """Remove all manifest entries."""
        self._entries.clear()
        if save:
            self.save()
