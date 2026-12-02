# Central Tool Registry & Mock/Real Switching (Stage 2)

This guide explains how RagQuest's central tool registry (`core/agents/`) separates **agent orchestration** (Developer C) from **retrieval** (Developer A) and **structured data / evidence** (Developer B).

## 1. Why the Central Registry Exists

In a multi-developer hackathon project, LangGraph agents should not import or hardcode Developer A's Qdrant/BM25 code or Developer B's DuckDB/SQL/log modules directly. Instead:

- Every tool has one **name**, **description**, **Pydantic input schema**, and **standardized `ToolResult` output** containing `Evidence` items.
- Agents call `registry.execute(name, args)` or `await registry.aexecute(name, args)`.
- Switching between `TOOL_MODE=mock` and `TOOL_MODE=real` swaps deterministic mocks for real A/B implementations without changing any agent code.

## 2. Module Layout

- `core/agents/tool_models.py`: `Evidence`, `ToolResult`, `ToolDefinition`, and input schemas for all 10 team tools.
- `core/agents/tool_errors.py`: Structured errors (`UnknownToolError`, `ToolInputValidationError`, `MissingToolImplementationError`, `DuplicateToolError`, `ToolModeError`, `InvalidToolResultError`, `ToolExecutionError`).
- `core/agents/tool_registry.py`: `ToolRegistry` and `create_default_registry()`.
- `core/agents/mocks/mock_tools.py`: Deterministic simulated implementations for all 10 tools.

## 3. Registration & Discovery

`create_default_registry()` pre-registers all 10 agreed tool contracts with their schemas and mock implementations:

```python
from core.agents import create_default_registry

registry = create_default_registry()  # reads TOOL_MODE from .env (default: "mock")

# Discover available tools and schemas
for tool in registry.list_tools():
    print(tool.name, tool.owner, tool.is_available(registry.mode))

summaries = registry.describe_tools()
```

### Custom Tool Registration

```python
from pydantic import BaseModel
from core.agents import ToolRegistry, ToolResult

class PingInput(BaseModel):
    target: str

def ping_real(target: str) -> ToolResult:
    return ToolResult(success=True, data={"pong": target})

registry = ToolRegistry(mode="real")
registry.register(
    name="ping",
    function=ping_real,
    input_schema=PingInput,
    description="Simple health-check tool",
)
```

Calling `register(...)` twice for the same implementation slot raises `DuplicateToolError` unless `replace=True` is passed.

## 4. Execution & Input Validation

```python
# Synchronous execution
result = registry.execute(
    "search_documents",
    {"query": "marketing campaign budget", "k": 5},
)
print(result.success, len(result.evidence))

# Asynchronous execution (safe for both sync and async tool functions)
result = await registry.aexecute(
    "search_documents",
    {"query": "marketing campaign budget"},
)
```

Execution lifecycle:
1. Looks up the tool (`UnknownToolError` if missing).
2. Validates arguments against the tool's Pydantic schema (`ToolInputValidationError` on missing/extra/invalid fields).
3. Selects `mock_fn` (when `mode == "mock"`) or `real_fn` (when `mode == "real"`).
4. Runs `async def` functions directly via `await` in `aexecute()`, and runs synchronous functions via `asyncio.to_thread()` so the event loop is not blocked.
5. Normalizes outputs into `ToolResult`, preserving `Evidence` items and recording `duration_ms` in `result.metadata` (logging only metadata, never raw sensitive arguments).

## 5. Mock Mode vs. Real Mode

Configure the mode via environment variable (`.env`) or in Python:

```env
# .env
TOOL_MODE=mock   # or "real"
```

```python
registry = create_default_registry(mode="mock")  # uses deterministic simulated data
registry.set_mode("real")                        # switches to registered A/B functions
```

**Important safety rule:** In `real` mode, if a tool does not have a real implementation registered, the registry raises `MissingToolImplementationError`. It **never** silently falls back to mock data.

## 6. How Developer A Connects Retrieval Tools

Developer A owns `search_documents`, `search_comms`, and `get_source_catalog`:

```python
from core.agents import SearchDocumentsInput, ToolResult, create_default_registry

# Developer A functions must accept the agreed keyword arguments and return ToolResult
# (or a dict matching the ToolResult schema)
def developer_a_search_documents(query: str, k: int = 8, filters: dict | None = None) -> ToolResult:
    ...

registry = create_default_registry(mode="real")
registry.register(
    name="search_documents",
    function=developer_a_search_documents,
    input_schema=SearchDocumentsInput,
)
# Or attach directly to an existing contract slot:
registry.register_real("search_comms", developer_a_search_comms)
registry.register_real("get_source_catalog", developer_a_get_source_catalog)
```

Expected Developer A signatures:
- `search_documents(query: str, k: int = 8, filters: dict | None = None) -> ToolResult`
- `search_comms(query: str, k: int = 8, filters: dict | None = None) -> ToolResult`
- `get_source_catalog() -> ToolResult`

## 7. How Developer B Connects Structured-Data & Evidence Tools

Developer B owns `query_sql`, `run_validated_sql`, `search_logs`, `resolve_entity`, `build_timeline`, `get_schema_cards`, and `verify_claims`:

```python
from core.agents import create_default_registry

registry = create_default_registry(mode="real")
registry.register_real("query_sql", dev_b_query_sql)
registry.register_real("run_validated_sql", dev_b_run_validated_sql)
registry.register_real("search_logs", dev_b_search_logs)
registry.register_real("resolve_entity", dev_b_resolve_entity)
registry.register_real("build_timeline", dev_b_build_timeline)
registry.register_real("get_schema_cards", dev_b_get_schema_cards)
registry.register_real("verify_claims", dev_b_verify_claims)
```

Expected Developer B signatures:
- `query_sql(question: str, max_rows: int = 200) -> ToolResult`
- `run_validated_sql(sql: str) -> ToolResult`
- `search_logs(query: str, filters: dict | None = None, limit: int = 50) -> ToolResult`
- `resolve_entity(name_or_id: str) -> ToolResult`
- `build_timeline(entity_ids: list[str], start: str | None = None, end: str | None = None) -> ToolResult`
- `get_schema_cards() -> ToolResult`
- `verify_claims(claims: list[Any], store: Any) -> ToolResult`

## 8. How Future LangGraph Agents Will Use the Registry

In Stage 3, LangGraph nodes will:
1. Read `registry.describe_tools()` to advertise available tools and JSON schemas to the LLM (via Stage 1's `get_llm()`).
2. Execute chosen tool calls through `await registry.aexecute(tool_name, args)`.
3. Collect returned `ToolResult.evidence` objects directly into investigation state without needing separate adapters for mock vs. real execution.
