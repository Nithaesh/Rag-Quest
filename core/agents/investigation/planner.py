"""Investigation planner using the central ToolRegistry for tool discovery."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from core.agents.investigation.config import InvestigationConfig
from core.agents.investigation.models import Hypothesis, InvestigationPlan, PlannedToolCall
from core.agents.investigation.prompts import PLAN_PROMPT, invoke_structured
from core.agents.tool_registry import ToolRegistry


def discover_available_tools(registry: ToolRegistry) -> list[dict[str, Any]]:
    """Return summaries of tools available in the registry's active mode."""
    available = registry.list_tools(available_only=True)
    return [tool.to_summary() for tool in available]


def action_signature(tool_name: str, arguments: dict[str, Any]) -> str:
    """Create a normalized string signature to avoid repeating equivalent tool calls."""
    normalized_args: dict[str, Any] = {}
    for k, v in arguments.items():
        if isinstance(v, str) and k in ("query", "question", "name_or_id", "sql"):
            normalized_args[k] = " ".join(v.strip().lower().split())
        else:
            normalized_args[k] = v
    return f"{tool_name}:{json.dumps(normalized_args, sort_keys=True, default=str)}"


def _format_tools_block(tool_summaries: list[dict[str, Any]]) -> str:
    if not tool_summaries:
        return "(no tools available in current mode)"
    lines: list[str] = []
    for item in tool_summaries:
        props = item.get("input_schema", {}).get("properties", {})
        required = item.get("input_schema", {}).get("required", [])
        lines.append(
            f"- {item['name']} ({item.get('owner')}): {item.get('description')}\n"
            f"  params={list(props.keys())} required={required}"
        )
    return "\n".join(lines)


async def plan_investigation_step(
    *,
    llm: BaseChatModel,
    registry: ToolRegistry,
    objective: str,
    hypotheses: list[Hypothesis],
    evidence_gaps: list[str],
    previous_actions: list[str],
    config: InvestigationConfig,
    tool_call_count: int,
    schema_cards: list[dict[str, Any]] | None = None,
    source_catalog: list[dict[str, Any]] | None = None,
    evidence_summary_block: str = "(none yet)",
) -> tuple[InvestigationPlan, list[str]]:
    """Plan the next set of non-duplicate, budget-compliant tool calls."""
    warnings: list[str] = []
    available_summaries = discover_available_tools(registry)
    if not available_summaries:
        return (
            InvestigationPlan(
                objective=objective,
                questions_to_answer=[],
                tool_calls=[],
            ),
            [f"No tools are available in '{registry.mode}' mode."],
        )

    remaining_budget = max(0, config.max_tool_calls - tool_call_count)
    max_for_step = min(config.max_tools_per_iteration, remaining_budget)
    if max_for_step <= 0:
        return (
            InvestigationPlan(objective=objective, questions_to_answer=[], tool_calls=[]),
            ["Tool-call budget exhausted before planning."],
        )

    hyp_block = "\n".join(
        f"- {h.hypothesis_id} [{h.status.value}]: {h.statement}" for h in hypotheses
    ) or "(none)"
    gaps_block = "\n".join(f"- {g}" for g in evidence_gaps) or "(none yet)"
    prev_block = "\n".join(f"- {a}" for a in previous_actions) or "(none)"

    schema_block = (
        "\n".join(
            f"- {c.get('table_name') or c.get('table')}: cols="
            f"{[col.get('name') if isinstance(col, dict) else str(col) for col in c.get('columns', [])]}"
            for c in (schema_cards or [])
        )
        or "(none loaded)"
    )
    catalog_block = (
        "\n".join(
            f"- {s.get('source_id')} ({s.get('source_type')})"
            for s in (source_catalog or [])[:25]
        )
        or "(none loaded)"
    )

    prompt = PLAN_PROMPT.format(
        tools_block=_format_tools_block(available_summaries),
        schema_cards_block=schema_block,
        source_catalog_block=catalog_block,
        evidence_summary_block=evidence_summary_block,
        hypotheses_block=hyp_block,
        gaps_block=gaps_block,
        previous_actions_block=prev_block,
        max_tools=max_for_step,
    )

    raw_plan = await invoke_structured(llm, InvestigationPlan, prompt)

    # Filter unknown, unavailable, duplicate, or over-budget tool calls
    available_names = {item["name"] for item in available_summaries}
    seen_sigs = set(previous_actions)
    filtered_calls: list[PlannedToolCall] = []

    for call in raw_plan.tool_calls:
        if len(filtered_calls) >= max_for_step:
            break
        if call.tool_name not in available_names:
            warnings.append(f"Skipped unavailable or unknown planned tool '{call.tool_name}'.")
            continue
        sig = action_signature(call.tool_name, call.arguments)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        filtered_calls.append(call)

    return (
        InvestigationPlan(
            objective=raw_plan.objective or objective,
            questions_to_answer=raw_plan.questions_to_answer,
            tool_calls=filtered_calls,
        ),
        warnings,
    )
