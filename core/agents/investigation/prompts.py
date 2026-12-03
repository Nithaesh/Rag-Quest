"""Prompt templates and structured LLM invocation helper for Stage 6."""

from __future__ import annotations

from typing import TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel

from core.llm.structured import invoke_structured_with_fallback

TModel = TypeVar("TModel", bound=BaseModel)


async def invoke_structured(
    llm: BaseChatModel,
    schema_cls: type[TModel],
    prompt: str,
) -> TModel:
    """Invoke ``llm`` with structured output and automatic JSON-parsing fallback."""
    return await invoke_structured_with_fallback(llm, schema_cls, prompt)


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
to investigate the question below using ONLY the grounded schema, catalog, and seed evidence.

STRICT RULES:
- These are candidate explanations to test, NOT established facts.
- ONLY mention entities (people, IDs, amounts, tables, filenames) that explicitly appear in
  the Question, Schema Cards, Source Catalog, or Seed Evidence below.
- NEVER invent person names, IDs, or currency amounts.
- Monetary values in this dataset are in Indian Rupees (INR / ₹), never USD ($).
- Use sequential IDs like "H1", "H2", "H3".

Objective: {objective}
Entities: {entities}
Time period: {time_period}
Ambiguities: {ambiguities}
Question: {question}

Schema Cards (tables, columns, sample values):
{schema_cards_block}

Source Catalog:
{source_catalog_block}

Seed Evidence:
{seed_evidence_block}
"""

REFINE_HYPOTHESES_PROMPT = """Refine or add up to {max_hypotheses} evidence-derived hypotheses
based on the newly retrieved records below.

RULES:
- Rewrite vague hypotheses into concrete, testable claims grounded in discovered IDs/records.
- Preserve existing hypothesis IDs where refining; add new IDs (e.g. H4) only for new leads.
- ONLY reference IDs, names, and amounts present in Retrieved Evidence.

Question: {question}
Existing Hypotheses:
{hypotheses_block}

Retrieved Evidence:
{evidence_block}
"""

PLAN_PROMPT = """Plan the next evidence-collection step for this investigation.

Available registered tools (use ONLY these exact tool names and parameter schemas):
{tools_block}

Schema Cards (available SQL tables & columns):
{schema_cards_block}

Source Catalog:
{source_catalog_block}

Evidence Collected So Far:
{evidence_summary_block}

Current Hypotheses:
{hypotheses_block}

Current Evidence Gaps:
{gaps_block}

Already Executed Actions (DO NOT repeat these exact calls):
{previous_actions_block}

RULES:
- Select up to {max_tools} high-value tool calls targeting OPEN/INCONCLUSIVE hypotheses or gaps.
- When planning `query_sql`, ALWAYS name the target SQL table(s) explicitly in `question`.
- Prefer `run_validated_sql` with `?` parameter binding when exact SQL is clearer.
- Never invent tool names or filter keys.
"""

DIRECT_ANSWER_PROMPT = """Answer the investigation question directly and concisely using ONLY
the Retrieved Evidence below.

Return valid JSON in exactly this shape:
{{
  "headline": [
    {{"label": "short label", "text": "one sentence", "evidence_ids": ["E1", "E2"]}}
  ],
  "supporting": [
    {{"text": "one sentence of supporting evidence", "evidence_ids": ["E1"]}}
  ],
  "gaps": ["user-relevant fact that could not be confirmed"]
}}

STRICT RULES:
- Produce 3 to 4 headline bullets. Each bullet is ONE short sentence and covers a distinct
  part of the question: entity, amount/metric, approval/requester, or policy/control finding.
- Use evidence reference IDs exactly as shown (E1, E2, ...). The application renders the
  canonical citations in code. Do NOT write citation brackets in `text`.
- Every bullet must cite at least one evidence reference that directly supports that sentence.
  Never attach unrelated or blanket references.
- Include 4 to 12 supporting bullets. Each is ONE sentence and cites the evidence it came from.
- Do not invent IDs, names, numbers, dates, or rules. Do not repeat a fact in multiple bullets.
- Do not write "Grounded record from", "Extractive summary", or processing notes.
- Policy/control checks must quote the rule sentence verbatim and compare it with a retrieved
  record value; if no rule can be checked, say so in `gaps`, not in a headline.
- Format Indian Rupee amounts with Indian digit grouping.

Question: {question}

Retrieved Evidence (reference IDs map to canonical citations):
{evidence_block}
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
