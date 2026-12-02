# Integration Phase 1: Developer A Retrieval + Developer C Agents + Frontend

This document describes the end-to-end integration on `main` connecting Developer A's ingestion/retrieval (`core/ingest/`, `core/retrieval/`) with Developer C's Tool Registry (`core/agents/tool_registry.py`), LangGraph Q&A & Investigation workflows (`core/agents/`), FastAPI SSE backend (`apps/api/`), and React frontend (`apps/web/`).

## 1. Integrated Architecture

```text
React Frontend (apps/web)
  ├─ Ask / Quick Q&A ──► POST /api/chat ──────────► Q&A LangGraph (Stage 3 + Stage 5 Grounding)
  ├─ Investigate     ──► POST /api/investigate ───► GET /api/investigate/{run_id}/stream (SSE)
  │                                                 └─► Investigation LangGraph (Stage 6 + Stage 5)
  ├─ Evidence Drawer ──► GET /api/evidence/{id}
  └─ Sources         ──► GET /api/sources & POST /api/sources/upload
                              │
                              ▼
                     Central Tool Registry (create_integrated_registry)
                       ├─ TOOL_MODE=real: Developer A (search_documents, search_comms, get_source_catalog)
                       │                  Developer B tools remain unregistered (MissingToolImplementationError)
                       └─ TOOL_MODE=mock: Deterministic simulated tools for all 10 contracts
```

## 2. Developer A Tool Imports & Signatures

Registered via `register_developer_a_tools()` / `create_integrated_registry()` in `core/agents/tool_registry.py`:

- `core.retrieval.tools.search_documents(query: str, k: int = 8, filters: dict[str, Any] | None = None) -> ToolResult`
- `core.retrieval.tools.search_comms(query: str, k: int = 8, filters: dict[str, Any] | None = None) -> ToolResult`
- `core.retrieval.tools.get_source_catalog() -> list[dict[str, Any]]`

`normalize_tool_result()` normalizes Developer A's `ToolResult(tool, ok, evidence)` and `Evidence(source_ref, text, locator, citation, timestamp, entities, score)` alongside Developer C's `ToolResult(success, tool_name)` and `Evidence(source_id, content)` without modifying Developer A's files.

## 3. API Endpoints (`apps/api/`)

- `GET /health`: Health, active `tool_mode`, and graph readiness.
- `POST /api/chat` & `POST /api/chat/stream`: Round 1 Q&A LangGraph execution + SSE progress.
- `POST /api/investigate`: Creates a `run_id` for Round 2 Investigation.
- `GET /api/investigate/{run_id}/stream`: Streams `trace` (`plan`, `thought`, `tool_call`, `tool_result`) and `final` (`InvestigationReport`) SSE events.
- `GET /api/investigate/{run_id}/report`: Fetches the completed report for `run_id`.
- `GET /api/evidence/{evidence_id}`: Returns cached `Evidence` items from recent runs.
- `GET /api/sources` & `POST /api/sources/upload`: Lists ingested sources via `get_source_catalog()` and saves/ingests uploaded files into `data/raw/`.

## 4. Configuration (`real` vs `mock`)

- Set `TOOL_MODE=real` in `.env` to run Developer A's live Qdrant + SQLite FTS5 hybrid retrieval.
- Set `TOOL_MODE=mock` (or open the frontend with `?mock=1`) to run offline with simulated fixtures.
- In `real` mode, missing Developer B tools raise `MissingToolImplementationError` and never silently fall back to mocks.

## 5. Pending Developer B Dependencies

The following structured-data tools remain pending from Developer B and are not fabricated:
- `query_sql(question, max_rows=200)`
- `run_validated_sql(sql)`
- `search_logs(query, filters=None, limit=50)`
- `resolve_entity(name_or_id)`
- `build_timeline(entity_ids, start=None, end=None)`
- `get_schema_cards()`
- `verify_claims(claims, store)`

## 6. Startup Commands

1. **Backend (from repo root):**
   ```powershell
   .\.venv\Scripts\uvicorn.exe apps.api.main:app --reload --port 8000
   ```
2. **Frontend (in a second terminal):**
   ```powershell
   cd apps/web
   npm run dev
   ```
   Vite proxies `/api` and `/health` to `http://127.0.0.1:8000`.
