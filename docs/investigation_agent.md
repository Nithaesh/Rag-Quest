# Autonomous Investigation Agent (Stage 6)

This guide explains RagQuest's Stage 6 autonomous investigation workflow (`core/agents/investigation/`), built with LangGraph, Stage 1's LLM factory, Stage 2's central `ToolRegistry`, and Stage 5's `GroundingEngine`.

## 1. Autonomous Investigation vs. Ordinary Q&A

- **Stage 3 Q&A Agent:** Answers a focused question in a single retrieval pass (`classify → route → execute → synthesize → ground`).
- **Stage 6 Investigation Agent:** Tackles open-ended root-cause questions (e.g., *"Why did Media Wave Interactive experience financial losses in Q3?"*) by generating competing **hypotheses**, planning **multi-step evidence collection**, analyzing findings and contradictions, updating hypothesis statuses, and **looping iteratively** until hypotheses are resolved or budgets are reached.

## 2. Compiled Graph Diagram

Generated directly from `core.agents.investigation.graph.graph.get_graph().draw_mermaid()`:

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	initialize_investigation(initialize_investigation)
	understand_question(understand_question)
	generate_hypotheses(generate_hypotheses)
	plan_investigation(plan_investigation)
	execute_investigation_tools(execute_investigation_tools)
	analyze_evidence(analyze_evidence)
	evaluate_hypotheses(evaluate_hypotheses)
	identify_evidence_gaps(identify_evidence_gaps)
	decide_next_step(decide_next_step)
	ground_investigation_findings(ground_investigation_findings)
	synthesize_investigation_result(synthesize_investigation_result)
	__end__([<p>__end__</p>]):::last
	__start__ --> initialize_investigation;
	analyze_evidence --> evaluate_hypotheses;
	decide_next_step -.-> ground_investigation_findings;
	decide_next_step -.-> plan_investigation;
	evaluate_hypotheses --> identify_evidence_gaps;
	execute_investigation_tools --> analyze_evidence;
	generate_hypotheses --> plan_investigation;
	ground_investigation_findings --> synthesize_investigation_result;
	identify_evidence_gaps --> decide_next_step;
	initialize_investigation --> understand_question;
	plan_investigation --> execute_investigation_tools;
	understand_question --> generate_hypotheses;
	synthesize_investigation_result --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## 3. Hypotheses, Planning, and the Conditional Loop

1. **`generate_hypotheses`**: Creates up to `max_hypotheses` (default `5`) candidate explanations (`OPEN` status)—never treated as facts.
2. **`plan_investigation`**: Discovers tools dynamically via `registry.list_tools(available_only=True)`, plans targeted tool calls, and filters out unknown, unavailable, duplicate (`previous_actions`), or over-budget calls.
3. **`execute_investigation_tools`**: Executes planned calls via `await registry.aexecute(...)`, preserving `ToolResult` and `Evidence` items (deduplicated by `evidence_id` in `evidence_by_id`) and isolating per-tool errors.
4. **`analyze_evidence` & `evaluate_hypotheses`**: Distinguishes what evidence establishes vs. suggests, avoids correlation-as-causation, and strictly filters `supporting_evidence_ids` / `contradicting_evidence_ids` against retrieved IDs. A hypothesis cannot become `SUPPORTED` or `REFUTED` without valid evidence IDs.
5. **`decide_next_step` (Stopping Conditions):**
   - **FINISH** when `iteration_count >= max_iterations` (default `3`, `budget_exhausted=True`).
   - **FINISH** when `tool_call_count >= max_tool_calls` (default `12`, `budget_exhausted=True`).
   - **FINISH** when no tools are available in the active mode (`budget_exhausted=True`).
   - **FINISH** when all hypotheses are `SUPPORTED` or `REFUTED` and `evidence_gaps` is empty.
   - **FINISH** when an iteration executes 0 new non-duplicate tool calls.
   - **CONTINUE** otherwise (`decide_next_step → plan_investigation`).
6. **`ground_investigation_findings`**: Reuses Stage 5 `GroundingEngine` to extract claims from the proposed conclusion and verify them against accumulated evidence before **`synthesize_investigation_result`** builds `InvestigationReport`.

## 4. How to Invoke

```python
import asyncio
from core.agents.investigation import ainvoke_investigation

async def main() -> None:
    state = await ainvoke_investigation(
        "Why did Media Wave Interactive experience financial losses in Q3?"
    )
    report = state["final_report"]
    print("Iterations:", report["iterations_completed"])
    print("Hypotheses:", [(h["hypothesis_id"], h["status"]) for h in report["hypotheses"]])
    print("Grounded Conclusion:\n", report["grounded_conclusion"])

asyncio.run(main())
```

Synchronous helper: `invoke_investigation("...")`.

## 5. Visualizing in LangGraph Studio

`langgraph.json` registers both `qa_agent` and `investigation_agent` (`./core/agents/investigation/graph.py:graph`):

```powershell
.\.venv\Scripts\Activate.ps1
langgraph dev --no-browser
```

Open `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024` and select **`investigation_agent`**.

## 6. Mock vs. Real Mode & Limitations

- **`TOOL_MODE=mock`:** Uses simulated tools from `ToolRegistry`; `InvestigationReport.limitations` explicitly notes simulated data.
- **`TOOL_MODE=real`:** Uses only tools registered by Developers A and B; never falls back to mocks. If no real tools are registered, the investigation stops honestly with `budget_exhausted=True`.
