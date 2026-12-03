"""Read-only source file detection and classification for data/raw/."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from core.ingest.config import PROJECT_ROOT
from core.ingest.exceptions import SourceDetectionError

SourceType = Literal[
    "pdf",
    "docx",
    "markdown",
    "text",
    "email",
    "slack",
    "json",
    "csv",
    "unknown",
]

DEFAULT_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DEFAULT_SKIP_DIRS: frozenset[str] = frozenset({"database", "logs", "__pycache__"})
_IGNORED_FILENAMES: frozenset[str] = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_SLACK_DIR_HINTS: frozenset[str] = frozenset({"slack", "slack_export", "slack_exports"})
_EMAIL_DIR_HINTS: frozenset[str] = frozenset({"email", "emails", "mail", "mbox"})


class DetectedSource(BaseModel):
    """Immutable descriptor for a source file discovered in the raw data directory."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    path: Path
    relative_path: str
    file_type: SourceType
    extension: str
    size_bytes: int
    sha256: str
    mtime_ns: int


def classify_source_type(path: Path, relative_path: str | None = None) -> SourceType:
    """Classify a file into a normalized source type using extension and path hints."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext == ".eml":
        return "email"
    if ext in {".md", ".markdown"}:
        return "markdown"
    if ext == ".csv":
        return "csv"

    dir_parts = (
        {part.lower() for part in Path(relative_path).parts[:-1]}
        if relative_path
        else {part.lower() for part in path.parts[:-1]}
    )

    if ext in {".json", ".jsonl"}:
        name_low = path.name.lower()
        if name_low in {"slack.json", "messages.json", "messages.jsonl"} or (
            dir_parts & _SLACK_DIR_HINTS
        ):
            return "slack"
        if name_low in {"emails.json", "emails.jsonl"} or (dir_parts & _EMAIL_DIR_HINTS):
            return "email"
        return "json"

    if ext == ".txt":
        if dir_parts & _SLACK_DIR_HINTS:
            return "slack"
        if dir_parts & _EMAIL_DIR_HINTS:
            return "email"
        return "text"

    return "unknown"


def compute_file_sha256(path: Path, *, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hex digest for a file using read-only streaming reads."""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(chunk_size):
                digest.update(chunk)
    except OSError as exc:
        raise SourceDetectionError(f"Failed to read file for hashing '{path}': {exc}") from exc
    return digest.hexdigest()


def _should_skip_file(filename: str) -> bool:
    lowered = filename.lower()
    return (
        filename.startswith(".")
        or filename.startswith("~$")
        or lowered in _IGNORED_FILENAMES
    )


def detect_sources(
    raw_dir: Path | str | None = None,
    *,
    skip_dirs: Iterable[str] | None = None,
    include_unknown: bool = False,
    compute_hash: bool = True,
) -> list[DetectedSource]:
    """Perform a read-only recursive scan of raw_dir, skipping database/ and logs/.

    Returns detected sources sorted deterministically by POSIX relative_path.
    """
    root = Path(raw_dir) if raw_dir is not None else DEFAULT_RAW_DIR
    if not root.exists():
        raise SourceDetectionError(f"Raw data directory does not exist: {root}")
    if not root.is_dir():
        raise SourceDetectionError(f"Raw data path is not a directory: {root}")

    resolved_root = root.resolve()
    effective_skip_dirs = (
        {name.lower() for name in skip_dirs}
        if skip_dirs is not None
        else set(DEFAULT_SKIP_DIRS)
    )

    discovered: list[DetectedSource] = []
    try:
        for current_root, dirnames, filenames in os.walk(resolved_root, followlinks=False):
            # Prune skipped and hidden directories in-place so os.walk never enters them.
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".") and d.lower() not in effective_skip_dirs
            )

            current_path = Path(current_root)
            for filename in sorted(filenames):
                if _should_skip_file(filename):
                    continue

                file_path = current_path / filename
                rel_posix = file_path.relative_to(resolved_root).as_posix()
                file_type = classify_source_type(file_path, rel_posix)
                if file_type == "unknown" and not include_unknown:
                    continue

                stat_result = file_path.stat()
                sha256 = compute_file_sha256(file_path) if compute_hash else ""
                discovered.append(
                    DetectedSource(
                        source_id=rel_posix,
                        path=file_path,
                        relative_path=rel_posix,
                        file_type=file_type,
                        extension=file_path.suffix.lower(),
                        size_bytes=stat_result.st_size,
                        sha256=sha256,
                        mtime_ns=stat_result.st_mtime_ns,
                    )
                )
    except SourceDetectionError:
        raise
    except OSError as exc:
        raise SourceDetectionError(f"Failed while scanning '{resolved_root}': {exc}") from exc

    discovered.sort(key=lambda item: item.relative_path)
    return discovered
