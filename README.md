# RagQuest

Enterprise RAG-based investigation system (30-hour hackathon project).

> **Current Status:** Stage 1 (LLM Infrastructure in `core/llm/`), Stage 2 (Central Tool Registry in `core/agents/tool_registry.py`), Stage 3 (LangGraph Q&A Agent in `core/agents/qa_graph.py`), and Stage 4 (FastAPI + SSE Backend in `apps/api/`) are implemented.
> Modules for ingestion, retrieval, structured data, evidence verification, and frontend are scaffolded for team integration.

## Requirements

- **Python:** 3.11 (verified with `Python 3.11.0`)
- **OS:** Windows (PowerShell) or Linux/macOS
- **Package manager:** `uv` (recommended) or `pip`

## Environment Setup (Windows PowerShell)

1. Create and activate the virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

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
