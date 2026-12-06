# Clarion (RagQuest)

Universal multi-source RAG & investigation system built with **Python 3.11+**, **LangGraph**, **FastAPI**, and **React (TypeScript + Vite)**.

Clarion answers direct document/knowledge questions in **Ask** mode and investigates complex operational, financial, and security questions in **Investigate** mode across structured databases (SQLite / DuckDB), unstructured documents (PDF, DOCX, Markdown, Text), communications (Email, Slack), and audit/system logs—producing citation-grounded answers and reports with timelines, policy/control checks, and verifiable evidence drawers.

---

## Key Features

- **Automatic Ask vs. Investigate Routing (`POST /api/classify-mode`):**
  - Automatically classifies incoming queries into direct **Ask** mode (`POST /api/chat`, `POST /api/chat/stream`) for general Q&A/document explanations or **Investigate** mode (`POST /api/investigate`) for multi-source forensic and root-cause analysis.
- **Data-First LangGraph Investigation (`core/agents/investigation/`):**
  - Runs preflight readiness checks (`core/agents/preflight.py`) and explores structured + unstructured sources (`explore_data`, `pivot_on_entities`) before forming or refining hypotheses.
  - Scoped entity resolution and multi-hop pivoting across SQL rows, emails, Slack threads, logs, and policy documents.
  - Deterministic, citation-grounded answer composition (`core/agents/investigation/answer_composer.py`) paired with structured LLM synthesis (`gemini`, `groq`, or local `ollama` via `core/llm/`) and automatic provider fallback.
  - Low-latency execution via parallel tool calls, cached Qdrant/embedding clients, and bounded investigation depth.
- **Canonical Citation Enforcement (`core/agents/tool_models.py`, `core/agents/investigation/citations.py`):**
  - Every claim is backed by verified evidence IDs and formatted using canonical locators:
    - `[DOC: <file>#p<page_or_section>]`
    - `[SQL: <table>:<primary_key>]`
    - `[LOG: <file>:<line>]`
    - `[EMAIL: <id>]`
    - `[SLACK: <id>]`
- **Multi-Source Retrieval & Structured Intelligence (`core/retrieval/`, `core/structured/`, `core/entities/`, `core/evidence/`):**
  - Hybrid dense (Qdrant) + lexical (SQLite FTS5) retrieval with Slack/email thread expansion and actor resolution.
  - Read-only DuckDB analytical SQL execution with `sqlglot` AST validation (`core/structured/validate.py`) and NL-to-SQL (`core/structured/nl2sql.py`).
  - Line-preserving log search and UTC timeline construction.
- **FastAPI + SSE Backend (`apps/api/`) & Interactive React Frontend (`apps/web/`):**
  - Real-time investigation streaming (`/api/investigate`, `/api/investigate/{run_id}/stream`), readiness diagnostics (`/api/health/readiness`), debug traces (`/api/investigate/{run_id}/debug`), and live source auto-sync + file upload (`/api/sources`, `/api/sources/upload`).
  - Interactive React UI with Ask & Investigation views, Source Constellation, Evidence drawer, Report export (`/api/investigate/{run_id}/report`), theme-adaptive dynamic gradient backdrop (`dark`, `light`, `slate`), and a scroll-compact bottom navigation dock.

---

## Project Structure

```text
RagQuest/
├── apps/
│   ├── api/                # FastAPI backend, schemas, SSE investigation & chat routes
│   └── web/                # React + TypeScript + Vite + Tailwind frontend
├── config/                 # LLM, calendar, and runtime YAML configs
├── core/
│   ├── agents/             # Tool registry, preflight, QA graph, LangGraph investigation pipeline
│   ├── entities/           # Entity resolution & UTC timeline builders
│   ├── evidence/           # Evidence store, verification, provenance, contradictions
│   ├── ingestion/          # Document, email, Slack, and log ingestion pipelines
│   ├── llm/                # Provider factory (Gemini, Groq, Ollama), retries, caching, audit
│   ├── retrieval/          # FTS5, Qdrant dense search, and unified retrieval tools
│   └── structured/         # Dataset profiling, DuckDB store, NL2SQL, SQL validation
├── data/                   # Raw datasets (data/raw/) and generated stores (data/store/)
├── docs/                   # Architecture, integration, and setup documentation
├── packages/contracts/     # Shared data contracts
├── scripts/                # Ingestion (ingest_all.py), profiling, smoke checks
└── tests/                  # Unit, integration, golden Q1/Q2, and generalization tests
```

---

## Setup & Installation

### 1. Python Environment (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"
# Or with pip:
# python -m pip install --upgrade pip
# pip install -e ".[dev]"
```

### 2. Environment Variables

Copy `.env.example` to `.env` and configure your LLM provider and dataset paths:

```powershell
Copy-Item .env.example .env
```

Key variables in `.env` (defaults in `config/llm.yaml`):
- `TOOL_MODE=real` (uses real local SQLite/DuckDB, Qdrant, FTS5, and log stores)
- `LLM_PRIMARY_PROVIDER=gemini` (or `groq`, `ollama`)
- `GEMINI_API_KEY` / `GROQ_API_KEY` / `OLLAMA_BASE_URL`
- `LLM_GEMINI_FAST_MODEL` / `LLM_GEMINI_REASONING_MODEL`

### 3. Frontend Dependencies

```powershell
cd apps/web
npm install
```

---

## Data Ingestion

Place raw dataset files under `data/raw/` (or upload via the UI `/api/sources/upload`) and build the FTS5, Qdrant, and DuckDB stores:

```powershell
.\.venv\Scripts\python.exe scripts\ingest_all.py
```

Optional read-only dataset profiling:

```powershell
.\.venv\Scripts\python.exe scripts\profile_dataset.py
```

---

## Running the App

Start the FastAPI backend:

```powershell
.\.venv\Scripts\uvicorn.exe apps.api.main:app --reload --port 8000
```

Start the React frontend (in a separate terminal):

```powershell
cd apps/web
npm run dev
```

Key API endpoints:
- `GET /health` & `GET /api/health/readiness` — store and LLM readiness checks
- `POST /api/classify-mode` — automatic Ask vs. Investigate routing
- `POST /api/chat` & `POST /api/chat/stream` — direct Ask mode Q&A
- `POST /api/investigate` & `GET /api/investigate/{run_id}/stream` — start and stream an investigation
- `GET /api/investigate/{run_id}/report` & `GET /api/investigate/{run_id}/debug` — report export, node trace, and diagnostics
- `GET /api/evidence/{evidence_id}` — fetch verified evidence details
- `GET /api/sources` & `POST /api/sources/upload` — list and upload/ingest source files in `data/raw/`

---

## Testing, Linting & Build

```powershell
# Run unit & integration tests (fast, no live LLM calls)
.\.venv\Scripts\pytest.exe -q --ignore=tests/test_golden_q1.py --ignore=tests/test_golden_q2.py

# Run live end-to-end golden & generalization tests (sequentially, requires dataset + LLM)
.\.venv\Scripts\pytest.exe tests/test_golden_q1.py tests/test_golden_q2.py -v

# Lint Python code
.\.venv\Scripts\ruff.exe check .

# Build frontend
cd apps/web
npm run build
```
