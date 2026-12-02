# RagQuest

Enterprise RAG-based investigation system (30-hour hackathon project).

> **Current Stage:** Stage 1 — Developer C LLM Infrastructure (`core/llm/`) + Developer B Divisions 1–3 (`core/structured/`).
> Modules for ingestion, retrieval, entity resolution, evidence verification, agents, API, and frontend are aligned for team integration.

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

Default model names, retry bounds, and cache settings live in `config/llm.yaml` and can be overridden in `.env`. See [docs/llm_setup.md](docs/llm_setup.md) for details.

## Quick Usage

```python
from core.llm.factory import get_llm

llm = get_llm(task="fast")
response = llm.invoke("Explain what RAG means.")

print(response.content)
```

## Developer B — Structured & Cross-Source Intelligence (`core/structured/`)

Implemented across Divisions 1–3:
- **Dataset Profiler (`Division 1`):** `.\.venv\Scripts\python.exe scripts\profile_dataset.py` (writes gitignored reports to `data/profile/`).
- **DuckDB Storage & Log/Comms Loaders (`Division 2`):** `core/structured/duckdb_store.py`, `core/structured/logs.py`, `core/structured/comms_loader.py`, `core/structured/schema.py`.
- **Schema Cards, NL-to-SQL & Safe SQL Tools (`Division 3`):** `core/structured/validate.py`, `core/structured/nl2sql.py`, `core/structured/tools.py` (`get_schema_cards`, `query_sql`, `run_validated_sql`, `search_logs`).

Run Developer B unit & integration tests:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation -v
```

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
