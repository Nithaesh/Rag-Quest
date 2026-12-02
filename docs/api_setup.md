# FastAPI Backend & SSE Streaming Guide (Stage 4)

This guide explains how RagQuest's FastAPI backend (`apps/api/`) exposes the Stage 3 LangGraph Q&A workflow over HTTP and Server-Sent Events (SSE).

## 1. Starting the Backend

Activate `.venv` and start Uvicorn from the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
uvicorn apps.api.main:app --reload --port 8000
```

Interactive OpenAPI docs are available at `http://127.0.0.1:8000/docs`.

### Environment Variables
- `TOOL_MODE`: `mock` (default) or `real`
- `API_CORS_ORIGINS`: Comma-separated allowed frontend origins (default: `http://localhost:3000,http://localhost:5173`)

## 2. Available Endpoints

### `GET /health`
Returns backend health, active `tool_mode`, and whether the Q&A graph initialized cleanly:

```json
{
  "status": "ok",
  "service": "ragquest-api",
  "version": "0.1.0",
  "tool_mode": "mock",
  "graph_ready": true
}
```

### `POST /api/chat`
Validates the request (`question` 1–2000 chars, optional `conversation_id` and `metadata`), runs `await qa_graph.ainvoke({"question": payload.question})`, and returns a structured `ChatResponse`.

**Example request:**
```json
{
  "question": "What happened to the Northstar Media marketing budget?",
  "conversation_id": "demo-001"
}
```

**Example response:**
```json
{
  "conversation_id": "demo-001",
  "question": "What happened to the Northstar Media marketing budget?",
  "answer": "...",
  "query_type": "database",
  "citations": ["sql:SELECT ..."],
  "evidence_ids": ["mock-sql-001"],
  "evidence": [...],
  "sources_used": ["sql:duckdb:invoices"],
  "tools_executed": ["query_sql"],
  "status": "completed",
  "warnings": [],
  "errors": []
}
```

### `POST /api/chat/stream`
Accepts the same `ChatRequest` JSON body and returns a `text/event-stream` SSE response backed by `qa_graph.astream_events(..., version="v2")`.

## 3. SSE Event Format & Types

Each frame follows standard SSE syntax:

```text
event: <event_name>
data: <json_payload>

```

Emitted event types (reflecting actual LangGraph node/tool execution):
- `status`: Workflow started (`status="started"`).
- `node_start`: A LangGraph node began (`node`).
- `node_complete`: A LangGraph node finished (`node`).
- `tool_start`: The `execute_tools` node began.
- `tool_complete`: Individual tool execution summary (`tool_name`, `mode`, `success`, `evidence_count`).
- `evidence`: Organized `Evidence` items returned by `organize_evidence`.
- `complete`: Final `ChatResponse` payload.
- `error`: Safe error notification if stream execution fails.

*(Note: Stage 4 streams node, tool, and evidence progress events rather than individual LLM token chunks.)*

## 4. Consuming the Stream in a React Frontend

Because `POST /api/chat/stream` uses `POST` with a JSON body, use `fetch()` with `ReadableStream` (or `@microsoft/fetch-event-source`):

```ts
const res = await fetch("http://127.0.0.1:8000/api/chat/stream", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ question: "What happened to Northstar Media?" }),
});

const reader = res.body!.getReader();
const decoder = new TextDecoder();
let buffer = "";

while (true) {
  const { value, done } = await reader.read();
  if (done) break;
  buffer += decoder.decode(value, { stream: true });
  const frames = buffer.split("\n\n");
  buffer = frames.pop() ?? "";
  for (const frame of frames) {
    // Parse "event:" and "data:" lines
    console.log(frame);
  }
}
```
