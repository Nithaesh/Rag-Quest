# RagQuest

Enterprise RAG-based investigation system (30-hour hackathon project).

> **Current Status:** Stage 1 (LLM Infrastructure in `core/llm/`), Stage 2 (Central Tool Registry in `core/agents/tool_registry.py`), Stage 3 (LangGraph Q&A Agent in `core/agents/qa_graph.py`), and Stage 4 (FastAPI + SSE Backend in `apps/api/`) are implemented.
> Modules for ingestion, retrieval, structured data, evidence verification, and frontend are scaffolded for team integration.

## Requirements

- **Python:** 3.11+ (Developer B verified on `Python 3.12.0`)
- **OS:** Windows (PowerShell) or Linux/macOS
- **Package manager:** `uv` (recommended) or `pip`

## Environment Setup (Windows PowerShell)

1. Create and activate the virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

> Note: If PowerShell script execution policy blocks `Activate.ps1`, invoke `.\.venv\Scripts\python.exe` directly.

2. Install dependencies from `pyproject.toml`:

```powershell
# Using uv
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"

# Or using pip
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

## Configuration

1. Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

2. Add your provider API keys in `.env` (never commit `.env` to Git):

- `GEMINI_API_KEY`: API key for Google Gemini (primary provider)
- `GROQ_API_KEY`: API key for Groq (fallback provider)
- `OLLAMA_BASE_URL`: Optional local Ollama server URL (defaults to `http://localhost:11434`)

Default model names, retry bounds, and cache settings live in `config/llm.yaml` and can be overridden in `.env`. See [docs/llm_setup.md](docs/llm_setup.md), [docs/tool_registry.md](docs/tool_registry.md), [docs/qa_agent.md](docs/qa_agent.md), and [docs/api_setup.md](docs/api_setup.md) for details.

- `TOOL_MODE`: Controls Stage 2 tool execution mode (`mock` by default, or `real` once Developer A/B implementations are registered).

## Quick Usage

```python
from core.llm.factory import get_llm

llm = get_llm(task="fast")
response = llm.invoke("Explain what RAG means.")

print(response.content)
```

## Developer B — Structured & Cross-Source Intelligence (Divisions 1–5)

### Scope & Implemented Modules
- **Division 1 — Read-Only Profiling (`core/structured/profile.py`, `scripts/profile_dataset.py`):** Recursive discovery, BOM/CSV/JSON/DOCX/PDF format detection, SQLite integrity/FK/relationship profiling, timezone/ambiguity checks, and sanitized Markdown/JSON summaries (`data/profile/`).
- **Division 2 — Analytical Storage & Structured Loaders (`core/structured/duckdb_store.py`, `logs.py`, `comms_loader.py`, `schema.py`):** Atomic SQLite-to-DuckDB import (`22,927` cells across `3,299` rows, `11` tables), physical-line-preserving log parsing (`48,000` records across `6` files), and email/Slack ingestion (`200` emails, `650` Slack messages).
- **Division 3 — Schema Cards, NL-to-SQL & Safe Execution (`core/structured/schema.py`, `validate.py`, `nl2sql.py`, `tools.py`):** Bounded schema cards, lexical + `sqlglot` AST + allowlist + `?` parameter validation, timeout cancellation, deterministic pattern NL-to-SQL (`generator_fn` hook for Dev C), and `ToolResponse` facades (`get_schema_cards`, `query_sql`, `run_validated_sql`, `search_logs`).
- **Division 4 — Entity Resolution & UTC Timelines (`core/entities/resolve.py`, `core/entities/timeline.py`):** 3-tier deterministic entity resolution (`9,279` canonical IDs, strict record-vs-person separation, no fuzzy auto-merge) and UTC chronological timelines preserving unparsed/ambiguous events (`resolve_entity`, `build_timeline`).
- **Division 5 — Evidence Store, Verification, Provenance & Contradictions (`core/evidence/store.py`, `verify.py`, `provenance.py`, `contradictions.py`):** Bounded `EV-SRC`/`EV-QRY`/`EV-AGG` store, read-only locator verification (`[SQL:]`, `[LOG:]`, `[EMAIL:]`, `[SLACK:]`; `[DOC:]` explicitly delegated to Dev A), `Decimal`-exact provenance, and non-adjudicated contradiction candidate detection.

### Setup & Test Commands (Developer B)
Requires `.venv` with Python `3.11+` (`3.12.0` verified), `duckdb>=2.0.1`, and `sqlglot>=30.36.0`, plus the local gitignored MWI dataset under `data/raw/mwi_dataset/`:

```powershell
# Profile dataset read-only (writes gitignored data/profile/*)
.\.venv\Scripts\python.exe scripts\profile_dataset.py

# Run complete Developer B regression suite (61 tests across 12 modules)
.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v

# Run Division 1 exhaustive profiler & CLI suite alone (18 tests)
.\.venv\Scripts\python.exe -m unittest tests.test_profile -v
```

### Documentation & Integration Status
- **Integration & Contract Guides:** [`docs/developer_b_integration_handoff.md`](docs/developer_b_integration_handoff.md), [`docs/cross_developer_integration_contract.md`](docs/cross_developer_integration_contract.md), [`docs/developer_b_testing_guide.md`](docs/developer_b_testing_guide.md), [`docs/developer_b_known_issues.md`](docs/developer_b_known_issues.md), [`docs/data_dictionary.md`](docs/data_dictionary.md).
- **Known Integration Limitations:** Division 6 Pydantic `ToolResult` / `Evidence` adapters (`extra="forbid"` inputs), external LLM `generator_fn` wiring, `[DOC: ...]` delegation with Developer A, `INT-07` CSV header line `1` agreement, and unified `.venv` dependency installation (`pytest`, `pydantic`, `langchain*` blocked offline by proxy `HTTP 407`) remain pending. Division 1 passed exhaustive validation (`PASS WITH LIMITATIONS`, `18/18`); exhaustive Batches 2–5 (Divisions 2–5 deep stress validation) remain pending beyond the `61/61` regression suite.

## Smoke Check & Verification

Run the Stage 1 smoke check:

```powershell
.\.venv\Scripts\python.exe scripts/llm_smoke_check.py
```

Run the lightweight unit tests and linter:

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\ruff.exe check .
```

## FastAPI Backend (Stage 4)

Start the local API server:

```powershell
.\.venv\Scripts\uvicorn.exe apps.api.main:app --reload --port 8000
```

See [docs/api_setup.md](docs/api_setup.md) for `/health`, `/api/chat`, and `/api/chat/stream` (SSE) details.
