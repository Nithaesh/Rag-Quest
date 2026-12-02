# Hybrid Retrieval & Ingestion Guide (Cycles 1–4)

This guide explains how RagQuest's local ingestion and hybrid retrieval stack works so any developer or agent tool on the team can search documents, emails, and Slack messages with deterministic citations.

## 1. Architecture Overview

Ingestion lives under `core/ingest/` and hybrid retrieval lives under `core/retrieval/`:

- `core/ingest/config.py`: Loads `config/retrieval.yaml` defaults plus `.env` and `RETRIEVAL_*` environment variables into `RetrievalSettings` (`pydantic-settings`).
- `core/ingest/index.py`: Writes dense embeddings (`BAAI/bge-small-en-v1.5`) into local embedded Qdrant (`data/store/qdrant`, collection `chunks`) and full chunk text + metadata into SQLite FTS5 (`data/store/fts.sqlite`, table `chunks_fts`).
- `core/ingest/manifest.py`: Tracks ingested files atomically in `data/store/manifest.json`.
- `core/retrieval/dense.py`: Queries local embedded Qdrant via `client.query_points(...)` with `Filter(must=[...])` metadata filters, hydrates chunk text from FTS5, and always closes the Qdrant client cleanly.
- `core/retrieval/bm25.py`: Queries SQLite FTS5 with safe query sanitization (handling IDs like `EMP-001`, `EM-0001`, `SL-0001`, quotes, and FTS5 operators) and matching metadata filters.
- `core/retrieval/fusion.py`: Merges dense and sparse ranked lists via Reciprocal Rank Fusion (`rrf_k=60` by default), deduplicating by `chunk_id` while preserving provenance.
- `core/retrieval/rerank.py`: Exposes `Reranker` and lazy `CrossEncoderReranker` (`BAAI/bge-reranker-base`), executing only when `RETRIEVAL_RERANK=true`.
- `core/retrieval/query_transform.py`: Uses `core.llm.factory.get_llm(task="fast")` to generate 2–3 recall-oriented query variants, falling back cleanly to `[original_query]` if LLM credentials/providers fail.
- `core/retrieval/tools.py`: Exposes the non-raising team contract functions (`search_documents`, `search_comms`, `get_source_catalog`) returning `ToolResult` / `Evidence` with canonical `cite()` strings.

## 2. Team Contract Usage

```python
from core.retrieval import get_source_catalog, search_comms, search_documents

# Search unstructured documents (PDF, DOCX, Markdown, text) -> [DOC: ref#loc]
doc_res = search_documents(
    "Q4 budget variance EMP-001",
    k=8,
    filters={"date_from": "2026-01-01", "date_to": "2026-12-31"},
)
if doc_res.ok:
    for ev in doc_res.evidence:
        print(ev.citation, ev.score, ev.text[:120])

# Search communications (EMAIL and SLACK) -> [EMAIL: ref] / [SLACK: ref]
comm_res = search_comms("vendor invoice #4421", k=8, filters={"source_type": "EMAIL"})

# Inspect ingested source files
catalog = get_source_catalog()
```

### Canonical Citation Formats (`cite()`)

All `Evidence.citation` values are generated strictly through `cite(source_type, source_ref, locator="")`:

- Documents (`DOC` / `PDF` / `DOCX` / `MARKDOWN` / `TEXT`): `[DOC: ref#loc]` (or `[DOC: ref]` when `locator` is empty)
- SQL (`SQL`): `[SQL: ref:loc]`
- Logs (`LOG`): `[LOG: ref:loc]`
- Emails (`EMAIL`): `[EMAIL: ref]`
- Slack (`SLACK`): `[SLACK: ref]`

### Supported Metadata Filters

Pass `filters` as an optional `dict` to `search_documents` or `search_comms`:

| Key | Accepted Value(s) | Behavior |
|---|---|---|
| `source_type` | `str` or sequence (e.g. `"PDF"`, `["EMAIL", "SLACK"]`) | Scoped within tool's allowed source types; `"DOC"` expands to PDF/DOCX/MARKDOWN/TEXT |
| `source_ref` | `str` or sequence | Exact match against `source_ref` |
| `date_from` / `date_to` | ISO-8601, `YYYY-MM-DD`, RFC 2822, Unix epoch, or `datetime` | Inclusive UTC bounds (bare `date_to` `YYYY-MM-DD` covers `23:59:59Z`) |
| `doc_type` | `str` or sequence | Matches `metadata.doc_type` |
| `version` | `str`, `int`, or sequence | Matches `metadata.version` |

## 3. Configuration (`config/retrieval.yaml` & `RETRIEVAL_*`)

Defaults live in `config/retrieval.yaml` and can be overridden in `.env` or environment variables:

| Variable | Purpose | Default |
|---|---|---|
| `RETRIEVAL_RAW_DATA_DIR` | Raw input corpus root | `data/raw` |
| `RETRIEVAL_CHUNK_SIZE_TOKENS` | Max tokens per chunk | `500` |
| `RETRIEVAL_CHUNK_OVERLAP_TOKENS` | Token overlap within a page/section/email | `80` |
| `RETRIEVAL_SLACK_CONTEXT_WINDOW` | Anchor ±N Slack messages in same channel/thread | `2` |
| `RETRIEVAL_EMBEDDING_MODEL_NAME` | SentenceTransformer dense model | `BAAI/bge-small-en-v1.5` |
| `RETRIEVAL_EMBEDDING_BATCH_SIZE` | Embedding batch size | `32` |
| `RETRIEVAL_QDRANT_PATH` | Local embedded Qdrant directory | `data/store/qdrant` |
| `RETRIEVAL_QDRANT_COLLECTION` | Qdrant collection name | `chunks` |
| `RETRIEVAL_FTS_SQLITE_PATH` | SQLite FTS5 database path | `data/store/fts.sqlite` |
| `RETRIEVAL_MANIFEST_PATH` | Atomic ingestion manifest path | `data/store/manifest.json` |
| `RETRIEVAL_DENSE_TOP_K` | Dense candidates retrieved per query | `30` |
| `RETRIEVAL_SPARSE_TOP_K` | Sparse BM25 candidates retrieved per query | `30` |
| `RETRIEVAL_RRF_K` | Reciprocal Rank Fusion smoothing constant | `60` |
| `RETRIEVAL_FINAL_TOP_K` | Default `k` returned by retrieval tools | `8` |
| `RETRIEVAL_RERANK` | Enable CrossEncoder second-stage reranking | `false` |
| `RETRIEVAL_RERANKER_MODEL` | CrossEncoder model name | `BAAI/bge-reranker-base` |

## 4. Ingestion, Smoke Check & Verification

Run incremental ingestion:

```powershell
.\.venv\Scripts\python.exe scripts/ingest_all.py
```

Run the retrieval smoke check:

```powershell
.\.venv\Scripts\python.exe scripts/retrieval_smoke_check.py --query "budget variance"
```

Run tests and linter:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_retrieval.py -v
.\.venv\Scripts\python.exe -m ruff check core/ingest core/retrieval scripts/ingest_all.py scripts/retrieval_smoke_check.py tests/test_retrieval.py
```
