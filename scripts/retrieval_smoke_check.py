"""Lightweight smoke check for RagQuest ingestion and hybrid retrieval."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.ingest.config import load_retrieval_settings  # noqa: E402
from core.retrieval import (  # noqa: E402
    get_source_catalog,
    rewrite_query,
    search_comms,
    search_documents,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("retrieval_smoke_check")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify RagQuest retrieval config, source catalog, and hybrid search.",
    )
    parser.add_argument(
        "--query",
        default="quarterly revenue variance",
        help="Sample query executed against documents and comms when indexes exist.",
    )
    parser.add_argument(
        "--k",
        type=int,
        default=3,
        help="Maximum evidence items to print per search tool (default: 3).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional path to retrieval.yaml (defaults to config/retrieval.yaml).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    print("=== RagQuest Cycle 4: Hybrid Retrieval Smoke Check ===")

    # 1. Load configuration
    settings = load_retrieval_settings(args.config)
    qdrant_dir = settings.resolve_path(settings.qdrant_path)
    fts_path = settings.resolve_path(settings.fts_sqlite_path)
    manifest_path = settings.resolve_path(settings.manifest_path)

    print(
        f"Embedding model  : {settings.embedding_model_name} "
        f"(batch={settings.embedding_batch_size})"
    )
    print(f"Qdrant store     : {qdrant_dir} (collection={settings.qdrant_collection})")
    print(f"SQLite FTS5      : {fts_path}")
    print(f"Manifest         : {manifest_path}")
    print(
        f"Hybrid params    : dense_top_k={settings.dense_top_k}, "
        f"sparse_top_k={settings.sparse_top_k}, rrf_k={settings.rrf_k}, "
        f"final_top_k={settings.final_top_k}"
    )
    print(f"Reranker         : enabled={settings.rerank}, model={settings.reranker_model}")

    # 2. Check query transform (with graceful offline fallback)
    variants = rewrite_query(args.query)
    print(f"Query variants   : {variants}")

    # 3. Inspect ingested source catalog
    catalog = get_source_catalog()
    print(f"Catalog sources  : {len(catalog)}")
    for entry in catalog[:5]:
        print(
            f"  - {entry['relative_path']} "
            f"(type={entry['source_type']}, chunks={entry['chunk_count']})"
        )

    if not qdrant_dir.exists() or not fts_path.exists() or not catalog:
        print("\n[SKIPPED LIVE SEARCH] Local vector/FTS5 stores are not populated yet.")
        print(
            "Action needed: run `.venv\\Scripts\\python.exe scripts/ingest_all.py` "
            "after placing source files in data/raw/."
        )
        return 0

    # 4. Run live hybrid retrieval checks across documents and comms
    doc_result = search_documents(args.query, k=args.k)
    comms_result = search_comms(args.query, k=args.k)

    for label, result in [("search_documents", doc_result), ("search_comms", comms_result)]:
        if not result.ok:
            print(f"\n[{label} FAILED] {result.error}")
            logger.error("%s returned error: %s", label, result.error)
            return 1
        print(f"\n[{label} OK] hits={len(result.evidence)}")
        for ev in result.evidence:
            print(f"  {ev.citation} score={ev.score:.4f} | {ev.text[:80].replace(chr(10), ' ')}")

    print("\nRetrieval smoke check completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
