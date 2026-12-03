"""End-to-end ingestion CLI: detect -> parse -> chunk -> embed -> index."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.ingest.chunk import ParsedItem, chunk_items  # noqa: E402
from core.ingest.config import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    RetrievalSettings,
    load_retrieval_settings,
)
from core.ingest.detect import DetectedSource, detect_sources  # noqa: E402
from core.ingest.embed import Embedder, SentenceTransformerEmbedder  # noqa: E402
from core.ingest.exceptions import IngestError  # noqa: E402
from core.ingest.index import HybridIndexer  # noqa: E402
from core.ingest.manifest import ManifestStore  # noqa: E402
from core.ingest.parse_docx import parse_docx  # noqa: E402
from core.ingest.parse_pdf import parse_pdf  # noqa: E402
from core.ingest.parse_text import (  # noqa: E402
    parse_email_attachments,
    parse_emails,
    parse_markdown,
    parse_slack_messages,
    parse_text_file,
)

_AUXILIARY_SLACK_FILES: frozenset[str] = frozenset(
    {
        "channels.json",
        "users.json",
        "groups.json",
        "dms.json",
        "mpims.json",
        "integration_logs.json",
    }
)
_EMAIL_JSON_NAMES: frozenset[str] = frozenset({"emails.json", "emails.jsonl"})
_SLACK_JSON_NAMES: frozenset[str] = frozenset({"messages.json", "messages.jsonl"})

SourceStatus = Literal[
    "indexed",
    "skipped_unchanged",
    "skipped_auxiliary",
    "skipped_unsupported",
    "deleted",
    "failed",
]


class SourceIngestResult(BaseModel):
    """Per-source outcome recorded during an ingestion run."""

    model_config = ConfigDict(frozen=True)

    relative_path: str
    source_kind: str
    status: SourceStatus
    chunk_count: int = Field(default=0, ge=0)
    detail: str = ""


class IngestSummary(BaseModel):
    """Aggregate summary of an ingestion CLI execution."""

    model_config = ConfigDict(frozen=True)

    raw_dir: Path
    total_detected: int = Field(ge=0)
    indexed_files: int = Field(ge=0)
    skipped_unchanged: int = Field(ge=0)
    skipped_other: int = Field(ge=0)
    deleted_files: int = Field(ge=0)
    failed_files: int = Field(ge=0)
    total_chunks_indexed: int = Field(ge=0)
    elapsed_seconds: float = Field(ge=0.0)
    results: list[SourceIngestResult] = Field(default_factory=list)


def _resolve_effective_kind(source: DetectedSource) -> str:
    """Resolve auxiliary JSON filenames when located directly in raw_dir."""
    name_lower = source.path.name.lower()
    if source.file_type == "slack" and name_lower in _AUXILIARY_SLACK_FILES:
        return "slack_auxiliary"
    if source.file_type == "json":
        if name_lower in _AUXILIARY_SLACK_FILES:
            return "slack_auxiliary"
        if name_lower in _EMAIL_JSON_NAMES:
            return "email"
        if name_lower in _SLACK_JSON_NAMES:
            return "slack"
    return source.file_type


def _parse_detected_source(source: DetectedSource, effective_kind: str) -> list[ParsedItem]:
    """Dispatch a DetectedSource to the appropriate document or comms parser."""
    ext = source.extension.lower()
    if effective_kind == "pdf":
        return list(parse_pdf(source.path, source_id=source.relative_path))
    if effective_kind == "docx":
        return list(parse_docx(source.path, source_id=source.relative_path))
    if effective_kind == "markdown":
        return list(parse_markdown(source.path, source_id=source.relative_path))
    if effective_kind == "text":
        return list(parse_text_file(source.path, source_id=source.relative_path))
    if effective_kind == "email":
        if ext in {".json", ".jsonl"}:
            return list(parse_emails(source.path, source_id=source.relative_path))
        if ext == ".txt":
            return list(parse_text_file(source.path, source_id=source.relative_path))
    if effective_kind == "slack":
        if ext in {".json", ".jsonl"}:
            return list(parse_slack_messages(source.path, source_id=source.relative_path))
        if ext == ".txt":
            return list(parse_text_file(source.path, source_id=source.relative_path))
    raise IngestError(f"Unsupported source kind '{effective_kind}' for '{source.relative_path}'")


def _is_ingestible_kind(effective_kind: str, extension: str) -> bool:
    ext = extension.lower()
    if effective_kind in {"pdf", "docx", "markdown", "text"}:
        return True
    return effective_kind in {"email", "slack"} and ext in {".json", ".jsonl", ".txt"}


def run_ingestion(
    *,
    raw_dir: Path | str | None = None,
    config_path: Path | str | None = None,
    force: bool = False,
    settings: RetrievalSettings | None = None,
    embedder: Embedder | None = None,
) -> IngestSummary:
    """Execute detect -> parse -> chunk -> embed -> index across raw_dir."""
    started = time.perf_counter()
    resolved_cfg_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    cfg = settings or load_retrieval_settings(resolved_cfg_path)
    import os

    env_dataset = os.getenv("MWI_DATASET_DIR", "").strip()
    if raw_dir is not None:
        resolved_raw_dir = Path(raw_dir).resolve()
    elif env_dataset and Path(env_dataset).is_dir():
        resolved_raw_dir = Path(env_dataset).resolve()
    else:
        resolved_raw_dir = cfg.resolve_path(cfg.raw_data_dir)

    sources = detect_sources(resolved_raw_dir)
    manifest = ManifestStore(settings=cfg)
    active_embedder: Embedder = embedder or SentenceTransformerEmbedder(settings=cfg)

    results: list[SourceIngestResult] = []
    attachment_units_by_source_id: dict[str, list[ParsedItem]] = {}

    # Order email JSON sources before standalone documents so attachment parent metadata attaches.
    ordered_sources = sorted(
        sources,
        key=lambda src: (0 if _resolve_effective_kind(src) == "email" else 1, src.relative_path),
    )
    results_by_path: dict[str, SourceIngestResult] = {}

    indexed_files = 0
    skipped_unchanged = 0
    skipped_other = 0
    deleted_files = 0
    failed_files = 0
    total_chunks_indexed = 0

    with HybridIndexer.from_settings(cfg, embedder=active_embedder) as indexer:
        for source in ordered_sources:
            effective_kind = _resolve_effective_kind(source)
            if effective_kind == "slack_auxiliary":
                skipped_other += 1
                results_by_path[source.relative_path] = SourceIngestResult(
                    relative_path=source.relative_path,
                    source_kind=source.file_type,
                    status="skipped_auxiliary",
                    detail="Auxiliary Slack metadata file",
                )
                continue

            if not _is_ingestible_kind(effective_kind, source.extension):
                skipped_other += 1
                results_by_path[source.relative_path] = SourceIngestResult(
                    relative_path=source.relative_path,
                    source_kind=effective_kind,
                    status="skipped_unsupported",
                    detail=f"Handled outside document/comms pipeline ({effective_kind})",
                )
                continue

            if not force and manifest.is_unchanged(source):
                existing = manifest.get(source.relative_path)
                existing_count = existing.chunk_count if existing is not None else 0
                skipped_unchanged += 1
                results_by_path[source.relative_path] = SourceIngestResult(
                    relative_path=source.relative_path,
                    source_kind=effective_kind,
                    status="skipped_unchanged",
                    chunk_count=existing_count,
                    detail="SHA-256 unchanged",
                )
                continue

            try:
                if source.relative_path in attachment_units_by_source_id:
                    parsed_items = attachment_units_by_source_id[source.relative_path]
                else:
                    parsed_items = _parse_detected_source(source, effective_kind)
                    is_email_json = (
                        effective_kind == "email"
                        and source.extension.lower() in {".json", ".jsonl"}
                    )
                    if is_email_json:
                        email_records = [
                            item for item in parsed_items if hasattr(item, "email_id")
                        ]
                        if email_records:
                            att_items = parse_email_attachments(
                                email_records,
                                emails_path=source.path,
                                raw_root=resolved_raw_dir,
                                ignore_unsupported=True,
                                skip_missing=True,
                            )
                            for att_item in att_items:
                                attachment_units_by_source_id.setdefault(
                                    att_item.source_id, []
                                ).append(att_item)

                chunks = chunk_items(parsed_items, cfg)
                written = indexer.index_chunks(
                    chunks,
                    replace_source_ids=[source.relative_path],
                )
                manifest.record_update(
                    relative_path=source.relative_path,
                    source_id=source.source_id,
                    source_kind=effective_kind,
                    sha256=source.sha256,
                    size_bytes=source.size_bytes,
                    chunk_count=written,
                    save=True,
                )
                indexed_files += 1
                total_chunks_indexed += written
                results_by_path[source.relative_path] = SourceIngestResult(
                    relative_path=source.relative_path,
                    source_kind=effective_kind,
                    status="indexed",
                    chunk_count=written,
                )
            except Exception as exc:
                failed_files += 1
                results_by_path[source.relative_path] = SourceIngestResult(
                    relative_path=source.relative_path,
                    source_kind=effective_kind,
                    status="failed",
                    detail=f"{type(exc).__name__}: {exc}",
                )

        # Clean up stale index entries if files were removed from raw_dir.
        detected_paths = {src.relative_path for src in sources}
        for stale_entry in manifest.list_entries():
            if stale_entry.relative_path not in detected_paths:
                try:
                    indexer.delete_source(stale_entry.relative_path)
                    manifest.remove(stale_entry.relative_path, save=True)
                    deleted_files += 1
                    results.append(
                        SourceIngestResult(
                            relative_path=stale_entry.relative_path,
                            source_kind=stale_entry.source_kind,
                            status="deleted",
                            chunk_count=0,
                            detail="Removed missing raw source",
                        )
                    )
                except Exception as exc:
                    failed_files += 1
                    results.append(
                        SourceIngestResult(
                            relative_path=stale_entry.relative_path,
                            source_kind=stale_entry.source_kind,
                            status="failed",
                            detail=f"Cleanup failed: {type(exc).__name__}: {exc}",
                        )
                    )

    ordered_results = [results_by_path[src.relative_path] for src in sources] + results
    elapsed = round(time.perf_counter() - started, 4)

    return IngestSummary(
        raw_dir=resolved_raw_dir,
        total_detected=len(sources),
        indexed_files=indexed_files,
        skipped_unchanged=skipped_unchanged,
        skipped_other=skipped_other,
        deleted_files=deleted_files,
        failed_files=failed_files,
        total_chunks_indexed=total_chunks_indexed,
        elapsed_seconds=elapsed,
        results=ordered_results,
    )


def _format_summary(summary: IngestSummary) -> str:
    lines = [
        "=== RagQuest Ingestion Summary ===",
        f"Raw directory : {summary.raw_dir}",
        f"Detected files: {summary.total_detected}",
    ]
    if summary.results:
        lines.append("-" * 72)
        for item in summary.results:
            detail_suffix = f" ({item.detail})" if item.detail else ""
            lines.append(
                f"  [{item.status:<19}] {item.relative_path} "
                f"[{item.source_kind}] chunks={item.chunk_count}{detail_suffix}"
            )
    else:
        lines.append("  No ingestible source files found.")

    lines.extend(
        [
            "-" * 72,
            (
                f"Indexed={summary.indexed_files}, "
                f"Skipped(unchanged)={summary.skipped_unchanged}, "
                f"Skipped(other)={summary.skipped_other}, "
                f"Deleted={summary.deleted_files}, "
                f"Failed={summary.failed_files}, "
                f"Chunks written={summary.total_chunks_indexed}, "
                f"Elapsed={summary.elapsed_seconds:.2f}s"
            ),
        ]
    )
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ingest raw documents, emails, and Slack exports into Qdrant and SQLite FTS5.",
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=None,
        help="Path to raw source directory (defaults to configured raw_data_dir, e.g. data/raw).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional path to retrieval YAML config (defaults to config/retrieval.yaml).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass manifest change checks and re-index all detected sources.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for end-to-end ingestion."""
    parser = _build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        summary = run_ingestion(
            raw_dir=args.raw_dir,
            config_path=args.config,
            force=args.force,
        )
    except IngestError as exc:
        print(f"Ingestion failed: {exc}", file=sys.stderr)
        return 1

    print(_format_summary(summary))
    try:
        import os
        import sqlite3

        cfg = load_retrieval_settings(args.config or DEFAULT_CONFIG_PATH)
        fts_path = cfg.resolve_path(cfg.fts_sqlite_path)
        if fts_path.is_file():
            with sqlite3.connect(f"file:{fts_path}?mode=ro", uri=True) as conn:
                counts = conn.execute(
                    "SELECT UPPER(source_type), COUNT(*) FROM chunks_fts GROUP BY UPPER(source_type)"
                ).fetchall()
            print("FTS5 chunks by source_type:", dict(counts))
        duck_path = Path(os.getenv("MWI_DUCKDB_PATH") or "data/store/mwi.duckdb")
        if duck_path.is_file():
            import duckdb

            with duckdb.connect(str(duck_path), read_only=True) as dconn:
                tbls = [r[0] for r in dconn.execute("SHOW TABLES").fetchall()]
            print(f"DuckDB tables ({len(tbls)}): {tbls}")
    except Exception:
        pass
    return 1 if summary.failed_files > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
