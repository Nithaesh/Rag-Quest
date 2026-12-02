"""Prompt templates and structured LLM invocation helper for Stage 6."""

from __future__ import annotations

import logging
import re
from typing import TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, ValidationError

from core.llm.exceptions import LLMError

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


def _extract_json_object(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1)
    brace_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if brace_match:
        return brace_match.group(0)
    return cleaned


async def invoke_structured(
    llm: BaseChatModel,
    schema_cls: type[TModel],
    prompt: str,
) -> TModel:
    """Invoke ``llm`` with structured output and automatic JSON-parsing fallback."""
    structured_error: Exception | None = None
    try:
        structured = llm.with_structured_output(schema_cls)
        parsed = await structured.ainvoke(prompt)
        if isinstance(parsed, schema_cls):
            return parsed
        if isinstance(parsed, dict):
            return schema_cls.model_validate(parsed)
    except LLMError as exc:
        if "NotImplementedError" not in str(exc):
            raise
        structured_error = exc
    except (NotImplementedError, OutputParserException, ValidationError, ValueError) as exc:
        structured_error = exc

    logger.debug(
        "Structured output fallback for %s (%s)",
        schema_cls.__name__,
        structured_error,
    )
    schema_hint = schema_cls.model_json_schema()
    fallback_prompt = (
        f"{prompt}\n\n"
        f"Respond ONLY with valid JSON matching this schema:\n{schema_hint}"
    )
    raw_msg = await llm.ainvoke(fallback_prompt)
    return schema_cls.model_validate_json(_extract_json_object(raw_msg.text))


UNDERSTAND_PROMPT = """Analyze the enterprise investigation question below.

Identify:
- `objective`: clear 1-sentence investigation goal.
- `entities`: only named companies, people, vendors, or IDs explicitly mentioned.
- `time_period`: only time ranges explicitly mentioned (null if none).
- `departments`: only departments explicitly mentioned.
- `metrics`: relevant business or operational metrics implied by the question.
- `ambiguities`: unclear terms or missing scope details.

NEVER invent entities or dates that are not in the question.

Question:
{question}
"""

HYPOTHESES_PROMPT = """Generate up to {max_hypotheses} plausible, distinct initial hypotheses
to investigate the question below.

RULES:
- These are candidate explanations to test, NOT established facts.
- Keep each hypothesis focused, testable, and distinct.
- Use sequential IDs like "H1", "H2", "H3".

Objective: {objective}
Entities: {entities}
Time period: {time_period}
Ambiguities: {ambiguities}
Question: {question}
"""

PLAN_PROMPT = """Plan the next evidence-collection step for this investigation.

Available registered tools (use ONLY these exact tool names and parameter schemas):
{tools_block}

Current Hypotheses:
{hypotheses_block}

Current Evidence Gaps:
{gaps_block}

Already Executed Actions (DO NOT repeat these exact calls):
{previous_actions_block}

Select up to {max_tools} high-value tool calls that target OPEN or INCONCLUSIVE hypotheses
or current evidence gaps. Explain why each tool is needed and what evidence you expect.
Never invent tool names. Only select tools that help test the hypotheses.
"""

ANALYZE_EVIDENCE_PROMPT = """Analyze the newly retrieved evidence and tool outputs below.

RULES:
1. Clearly distinguish what the evidence explicitly establishes vs. what it merely suggests.
2. NEVER claim causality merely because two events happened around the same time.
3. Preserve exact `evidence_id` values from the Retrieved Evidence list.
4. Note any contradictions across sources.

Objective: {objective}
Hypotheses:
{hypotheses_block}

Retrieved Evidence:
{evidence_block}

Recent Tool Summaries:
{tool_summaries_block}
"""

EVALUATE_HYPOTHESES_PROMPT = """Evaluate each hypothesis against the accumulated evidence
and findings.

RULES:
- SUPPORTED: relevant retrieved evidence directly supports the hypothesis.
- REFUTED: relevant retrieved evidence directly contradicts the hypothesis.
- INCONCLUSIVE: evidence is insufficient, partial, or ambiguous.
- OPEN: not yet investigated.
- Include ONLY `evidence_id` values present in the Retrieved Evidence list below.
- Do NOT mark a hypothesis SUPPORTED without citing supporting_evidence_ids.

Hypotheses:
{hypotheses_block}

Findings:
{findings_block}

Retrieved Evidence IDs and Summaries:
{evidence_block}
"""

GAPS_PROMPT = """Identify remaining evidence gaps and unanswered questions.

Hypotheses:
{hypotheses_block}

Contradictions:
{contradictions_block}

Retrieved Evidence Count: {evidence_count}
Errors Encountered: {errors_block}

List concrete missing records, unanswered sub-questions, or unresolved contradictions.
"""

SYNTHESIZE_REPORT_PROMPT = """Write a concise executive summary and conclusion for this
investigation.

RULES:
1. Distinguish established findings from candidate explanations and evidence gaps.
2. NEVER claim causation without direct supporting evidence.
3. Explicitly note if the investigation budget was exhausted or tools were unavailable.
4. Cite exact `[citation]` or `[evidence_id]` references from Retrieved Evidence where
   making factual statements.

Question: {question}
Objective: {objective}
Budget Exhausted: {budget_exhausted} ({decision_reason})

Hypotheses:
{hypotheses_block}

Findings:
{findings_block}

Contradictions:
{contradictions_block}

Evidence Gaps:
{gaps_block}

Retrieved Evidence:
{evidence_block}
"""
