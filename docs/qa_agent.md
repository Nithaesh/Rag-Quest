# LangGraph Q&A Agent (Stage 3)

This guide explains RagQuest's first working LangGraph Q&A workflow (`core/agents/qa_*.py`), built on top of Stage 1's LLM factory (`core/llm/`) and Stage 2's central tool registry (`core/agents/tool_registry.py`).

## 1. Why LangGraph & What a `StateGraph` Is

A plain single-shot prompt cannot decide which tools to call, handle partial retrieval failures, or verify citation references before replying.

In **LangGraph**, a **`StateGraph`** models the agent as a clear, deterministic flowchart:
- **State (`QAState`):** A shared JSON-serializable dictionary passed from step to step (`question`, `query_type`, `selected_tools`, `evidence`, `answer`, `citations`, `errors`, `status`, `response`).
- **Nodes:** Modular async Python functions that each read part of the state and return updates.
- **Edges & Conditional Routing:** Explicit rules deciding which node runs next (for example, skipping tools on greetings, refusing to guess when evidence is empty, and allowing at most one citation revision).

## 2. Workflow Diagram

```text
START
  │
  ▼
classify_question (Stage 1 fast LLM + structured output / JSON fallback)
  ├── general_or_unsupported ──► handle_unsupported ──────────────────────► finalize ──► END
  └── supported query_type ───► route_tools
                                   │
                                   ▼
                             execute_tools (Stage 2 ToolRegistry: mock or real)
                                   │
                                   ▼
                             organize_evidence (preserve & deduplicate Evidence)
                                   ├── no evidence ──► handle_insufficient_evidence ──► finalize ──► END
                                   └── has evidence ─► synthesize_answer (Stage 1 reasoning LLM)
                                                          │
                                                          ▼
                                                    check_citations
                                                      ├── invalid & revisions < 1 ──► synthesize_answer (max 1 retry)
                                                      └── valid or revision cap ─────► finalize ──► END
```

## 3. Nodes & Responsibilities

1. **`classify_question`** (`core/agents/qa_nodes.py`): Uses `get_llm(task="fast")` with `with_structured_output(QuestionClassification)` (falling back to validated JSON parsing if a provider/model does not support tool-based structured output). Assigns one of 8 categories: `document`, `communication`, `database`, `log`, `entity`, `timeline`, `multi_source`, or `general_or_unsupported`.
2. **`route_tools`** (`core/agents/qa_router.py`): Maps the classification to registered tool names (`search_documents`, `search_comms`, `query_sql`, `search_logs`, `resolve_entity`, `build_timeline`), validates they exist in `ToolRegistry`, and builds validated input dictionaries.
3. **`execute_tools`**: Calls `await registry.aexecute(tool_name, args)` for each selected tool. Individual tool failures are recorded in `errors` without discarding results from tools that succeeded.
4. **`organize_evidence`**: Collects all `Evidence` objects from `tool_results`, deduplicates by `(evidence_id, citation)`, and preserves `source_id`, `citation`, and `metadata`.
5. **`synthesize_answer`**: Uses `get_llm(task="reasoning")` and `core/agents/prompts/answer_synthesis.txt` to write a grounded answer distinguishing **Facts** from **Interpretation** and citing retrieved sources inline.
6. **`check_citations`**: Lightweight integrity check extracting bracketed references (`[...]` or `【...】`) from the draft answer and verifying each matches a retrieved `citation` or `evidence_id`. If invalid references appear, triggers **at most 1** controlled revision; if still invalid afterward, strips unsupported reference markers and adds a warning. *(This is an ID/citation integrity check, not Developer B's full claim/citation verification.)*
7. **`handle_unsupported` / `handle_insufficient_evidence` / `finalize`**: Controlled exit paths that build a standardized `QAResponse` dictionary in `state["response"]` without fabricating evidence.

## 4. How to Invoke the Q&A Agent

```python
import asyncio
from core.agents.qa_graph import create_qa_graph

async def main() -> None:
    graph = create_qa_graph()  # uses TOOL_MODE from .env (default: "mock")
    state = await graph.ainvoke({
        "question": "What happened to the Northstar Media marketing budget?"
    })
    response = state["response"]
    print("Status:", response["status"])
    print("Tools:", response["tools_executed"])
    print("Citations:", response["citations"])
    print(response["answer"])

asyncio.run(main())
```

### Input & Output Contract
- **Input:** `{"question": "<user question>"}`
- **Output (`state["response"]`, serialized `QAResponse`):**
  - `question`, `answer`, `query_type`, `citations`, `evidence_ids`, `evidence`, `sources_used`, `tools_executed`, `status` (`"completed" | "unsupported" | "insufficient_evidence" | "failed"`), `warnings`, `errors`.

## 5. Mock vs. Real Mode

The graph never imports mock functions or Developer A/B modules directly — every tool call goes through `ToolRegistry`:

- **`TOOL_MODE=mock` (default):** Runs deterministic simulated tools from `core/agents/mocks/mock_tools.py` so Stage 3 can be tested independently.
- **`TOOL_MODE=real`:** Uses real Developer A and Developer B functions registered on `ToolRegistry`. Missing implementations fail explicitly (`MissingToolImplementationError` recorded in `errors`) and never silently fall back to mocks.
