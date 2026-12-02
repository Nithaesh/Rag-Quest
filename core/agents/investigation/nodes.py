"""Modular LangGraph node implementations for Stage 6 autonomous investigation."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, ValidationError

from core.agents.grounding.grounding_engine import GroundingEngine
from core.agents.investigation.config import InvestigationConfig, load_investigation_config
from core.agents.investigation.models import (
    Hypothesis,
    HypothesisStatus,
    InvestigationFinding,
    InvestigationPlan,
    InvestigationReport,
    InvestigationScope,
)
from core.agents.investigation.planner import (
    action_signature,
    discover_available_tools,
    plan_investigation_step,
)
from core.agents.investigation.prompts import (
    ANALYZE_EVIDENCE_PROMPT,
    EVALUATE_HYPOTHESES_PROMPT,
    GAPS_PROMPT,
    HYPOTHESES_PROMPT,
    SYNTHESIZE_REPORT_PROMPT,
    UNDERSTAND_PROMPT,
    invoke_structured,
)
from core.agents.investigation.routing import evaluate_stopping_decision
from core.agents.investigation.state import InvestigationState
from core.agents.tool_errors import ToolError
from core.agents.tool_registry import ToolRegistry
from core.llm.audit import get_current_audit_tracker, llm_node_context
from core.llm.exceptions import LLMError
from core.llm.factory import get_llm

logger = logging.getLogger(__name__)


class _HypothesesOutput(BaseModel):
    hypotheses: list[Hypothesis] = Field(default_factory=list)


class _AnalysisOutput(BaseModel):
    findings: list[InvestigationFinding] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)


class _HypothesisEvalItem(BaseModel):
    hypothesis_id: str
    status: HypothesisStatus
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    explanation: str = ""


class _HypothesisEvalOutput(BaseModel):
    evaluations: list[_HypothesisEvalItem] = Field(default_factory=list)


class _GapsOutput(BaseModel):
    evidence_gaps: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)


class _ConclusionOutput(BaseModel):
    executive_summary: str = Field(..., min_length=1)
    proposed_conclusion: str = Field(..., min_length=1)


def _format_evidence_map(
    evidence_by_id: dict[str, dict[str, Any]],
    *,
    max_items: int = 18,
    max_chars_per_item: int = 360,
) -> str:
    if not evidence_by_id:
        return "(no evidence collected yet)"
    lines: list[str] = []
    items = list(evidence_by_id.items())
    for eid, item in items[:max_items]:
        raw_content = str(item.get("content") or "").strip()
        if len(raw_content) > max_chars_per_item:
            raw_content = raw_content[:max_chars_per_item].rstrip() + "..."
        lines.append(
            f"- evidence_id={eid} | source={item.get('source_type')}:{item.get('source_id')} "
            f"| citation={item.get('citation')}\n  content: {raw_content}"
        )
    if len(items) > max_items:
        omitted = len(items) - max_items
        lines.append(f"... ({omitted} additional evidence item(s) omitted for brevity)")
    return "\n".join(lines)


class InvestigationNodeSuite:
    """Encapsulates all 11 Stage 6 investigation nodes with injected LLM & ToolRegistry."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        fast_llm: BaseChatModel | None = None,
        reasoning_llm: BaseChatModel | None = None,
        grounding_llm: BaseChatModel | None = None,
        config: InvestigationConfig | None = None,
    ) -> None:
        self.registry = registry
        self._fast_llm = fast_llm
        self._reasoning_llm = reasoning_llm
        self._grounding_llm = grounding_llm
        self._default_config = config or load_investigation_config()

    def _get_fast_llm(self) -> BaseChatModel:
        if self._fast_llm is None:
            self._fast_llm = get_llm(task="fast")
        return self._fast_llm

    def _get_reasoning_llm(self) -> BaseChatModel:
        if self._reasoning_llm is None:
            self._reasoning_llm = get_llm(task="reasoning")
        return self._reasoning_llm

    def _get_grounding_llm(self) -> BaseChatModel:
        if self._grounding_llm is not None:
            return self._grounding_llm
        return self._get_fast_llm()

    def _get_planner_llm(self) -> BaseChatModel:
        # Preserve explicit reasoning_llm injection for scripted tests; use fast LLM in production.
        if self._reasoning_llm is not None and self._fast_llm is not None:
            return self._reasoning_llm
        return self._get_fast_llm()

    async def initialize_investigation(self, state: InvestigationState) -> dict[str, Any]:
        """Node 1: Initialize investigation ID, counters, budgets, and empty collections."""
        cfg = InvestigationConfig.model_validate(
            state.get("config") or self._default_config.model_dump()
        )
        inv_id = state.get("investigation_id") or f"inv-{uuid4().hex[:12]}"
        logger.info("Investigation initialized | id=%s mode=%s", inv_id, self.registry.mode)
        return {
            "investigation_id": inv_id,
            "config": cfg.model_dump(),
            "hypotheses": [],
            "tool_results": [],
            "evidence_by_id": {},
            "findings": [],
            "contradictions": [],
            "evidence_gaps": [],
            "unresolved_questions": [],
            "iteration_count": 0,
            "tool_call_count": 0,
            "last_iteration_tool_calls": 0,
            "previous_actions": [],
            "next_decision": "CONTINUE",
            "decision_reason": "",
            "budget_exhausted": False,
            "errors": [],
            "warnings": [],
        }

    async def understand_question(self, state: InvestigationState) -> dict[str, Any]:
        """Node 2: Identify investigation objective, explicit entities, time period, and scope."""
        question = (state.get("question") or "").strip()
        if not question:
            scope = InvestigationScope(
                objective="No investigation question provided.",
                ambiguities=["Empty question."],
            )
            return {"scope": scope.model_dump(mode="json")}

        try:
            with llm_node_context("investigation:understand_question"):
                scope = await invoke_structured(
                    self._get_fast_llm(),
                    InvestigationScope,
                    UNDERSTAND_PROMPT.format(question=question),
                )
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("understand_question fallback due to: %s", exc)
            scope = InvestigationScope(
                objective=question,
                ambiguities=[f"Automatic scope parsing failed: {type(exc).__name__}"],
            )
            return {
                "scope": scope.model_dump(mode="json"),
                "warnings": [*(state.get("warnings") or []), f"Scope fallback: {exc}"],
            }

        return {"scope": scope.model_dump(mode="json")}

    async def generate_hypotheses(self, state: InvestigationState) -> dict[str, Any]:
        """Node 3: Generate a small, distinct set of initial candidate hypotheses."""
        cfg = InvestigationConfig.model_validate(state.get("config") or {})
        scope = InvestigationScope.model_validate(
            state.get("scope") or {"objective": state.get("question", "")}
        )
        prompt = HYPOTHESES_PROMPT.format(
            max_hypotheses=cfg.max_hypotheses,
            objective=scope.objective,
            entities=scope.entities,
            time_period=scope.time_period or "unspecified",
            ambiguities=scope.ambiguities,
            question=state.get("question", ""),
        )

        try:
            with llm_node_context("investigation:generate_hypotheses"):
                out = await invoke_structured(self._get_reasoning_llm(), _HypothesesOutput, prompt)
            raw_hypotheses = out.hypotheses[: cfg.max_hypotheses]
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("generate_hypotheses failed safely: %s", exc)
            fallback = Hypothesis(
                hypothesis_id="H1",
                statement=f"Primary investigation into: {scope.objective}",
                rationale="Fallback hypothesis created when LLM hypothesis generation failed.",
                status=HypothesisStatus.OPEN,
            )
            return {
                "hypotheses": [fallback.model_dump(mode="json")],
                "errors": [*(state.get("errors") or []), f"generate_hypotheses: {exc}"],
            }

        normalized: list[dict[str, Any]] = []
        for idx, hyp in enumerate(raw_hypotheses, start=1):
            clean = hyp.model_copy(
                update={
                    "hypothesis_id": hyp.hypothesis_id or f"H{idx}",
                    "status": HypothesisStatus.OPEN,
                    "supporting_evidence_ids": [],
                    "contradicting_evidence_ids": [],
                }
            )
            normalized.append(clean.model_dump(mode="json"))

        return {"hypotheses": normalized}

    async def plan_investigation(self, state: InvestigationState) -> dict[str, Any]:
        """Node 4: Plan next non-duplicate tool calls using ToolRegistry discovery."""
        cfg = InvestigationConfig.model_validate(state.get("config") or {})
        scope = InvestigationScope.model_validate(
            state.get("scope") or {"objective": state.get("question", "")}
        )
        hypotheses = [Hypothesis.model_validate(h) for h in state.get("hypotheses") or []]
        gaps = list(state.get("evidence_gaps") or [])
        prev = list(state.get("previous_actions") or [])
        tool_call_count = state.get("tool_call_count", 0)

        try:
            with llm_node_context("investigation:plan_investigation"):
                plan, plan_warnings = await plan_investigation_step(
                    llm=self._get_planner_llm(),
                    registry=self.registry,
                objective=scope.objective,
                hypotheses=hypotheses,
                evidence_gaps=gaps,
                previous_actions=prev,
                config=cfg,
                tool_call_count=tool_call_count,
            )
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("plan_investigation failed safely: %s", exc)
            plan = InvestigationPlan(objective=scope.objective, tool_calls=[])
            plan_warnings = [f"Planning failed: {exc}"]

        return {
            "current_plan": plan.model_dump(mode="json"),
            "warnings": [*(state.get("warnings") or []), *plan_warnings],
        }

    async def execute_investigation_tools(self, state: InvestigationState) -> dict[str, Any]:
        """Node 5: Execute planned tools through ToolRegistry respecting budgets."""
        cfg = InvestigationConfig.model_validate(state.get("config") or {})
        plan = InvestigationPlan.model_validate(
            state.get("current_plan") or {"objective": state.get("question", "")}
        )
        evidence_by_id = dict(state.get("evidence_by_id") or {})
        tool_results = list(state.get("tool_results") or [])
        previous_actions = list(state.get("previous_actions") or [])
        errors = list(state.get("errors") or [])

        iteration_count = state.get("iteration_count", 0) + 1
        tool_call_count = state.get("tool_call_count", 0)
        calls_this_iter = 0

        for call in plan.tool_calls:
            if tool_call_count >= cfg.max_tool_calls:
                break
            sig = action_signature(call.tool_name, call.arguments)
            if sig in previous_actions:
                continue

            previous_actions.append(sig)
            tool_call_count += 1
            calls_this_iter += 1

            try:
                result = await self.registry.aexecute(
                    call.tool_name,
                    call.arguments,
                    raise_on_error=True,
                )
            except ToolError as exc:
                logger.warning(
                    "Investigation tool '%s' failed (iter=%d): %s",
                    call.tool_name,
                    iteration_count,
                    exc,
                )
                errors.append(f"iter{iteration_count}:{call.tool_name}: {exc}")
                continue

            if not result.success and result.error:
                errors.append(f"iter{iteration_count}:{call.tool_name}: {result.error}")

            for ev in result.evidence:
                if len(evidence_by_id) >= cfg.max_evidence_items:
                    break
                if ev.evidence_id not in evidence_by_id:
                    evidence_by_id[ev.evidence_id] = ev.model_dump(mode="json")

            tool_results.append(
                {
                    "iteration": iteration_count,
                    "tool_name": result.tool_name,
                    "mode": result.mode,
                    "success": result.success,
                    "data_preview": json.dumps(result.data, default=str)[:400],
                    "evidence_ids": [ev.evidence_id for ev in result.evidence],
                }
            )

        logger.info(
            "Investigation iteration %d executed %d tool(s); total_evidence=%d",
            iteration_count,
            calls_this_iter,
            len(evidence_by_id),
        )
        return {
            "iteration_count": iteration_count,
            "tool_call_count": tool_call_count,
            "last_iteration_tool_calls": calls_this_iter,
            "previous_actions": previous_actions,
            "evidence_by_id": evidence_by_id,
            "tool_results": tool_results,
            "errors": errors,
        }

    async def analyze_evidence(self, state: InvestigationState) -> dict[str, Any]:
        """Node 6: Analyze accumulated evidence into findings and contradictions."""
        evidence_by_id = state.get("evidence_by_id") or {}
        if not evidence_by_id:
            return {
                "findings": state.get("findings") or [],
                "contradictions": state.get("contradictions") or [],
            }

        scope = InvestigationScope.model_validate(
            state.get("scope") or {"objective": state.get("question", "")}
        )
        hyp_block = "\n".join(
            f"- {h.get('hypothesis_id')}: {h.get('statement')}"
            for h in state.get("hypotheses") or []
        )
        tool_summaries = "\n".join(
            f"- iter {t.get('iteration')} {t.get('tool_name')}: {t.get('data_preview')}"
            for t in (state.get("tool_results") or [])[-6:]
        )

        prompt = ANALYZE_EVIDENCE_PROMPT.format(
            objective=scope.objective,
            hypotheses_block=hyp_block or "(none)",
            evidence_block=_format_evidence_map(evidence_by_id),
            tool_summaries_block=tool_summaries or "(none)",
        )

        try:
            with llm_node_context("investigation:analyze_evidence"):
                analysis = await invoke_structured(
                    self._get_reasoning_llm(), _AnalysisOutput, prompt
                )
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("analyze_evidence failed safely: %s", exc)
            return {
                "errors": [*(state.get("errors") or []), f"analyze_evidence: {exc}"],
            }

        valid_ids = set(evidence_by_id.keys())
        cleaned_findings: list[dict[str, Any]] = []
        for idx, f in enumerate(analysis.findings, start=1):
            sup = [eid for eid in f.supporting_evidence_ids if eid in valid_ids]
            con = [eid for eid in f.contradicting_evidence_ids if eid in valid_ids]
            cleaned_findings.append(
                f.model_copy(
                    update={
                        "finding_id": f.finding_id or f"F{idx}",
                        "supporting_evidence_ids": sup,
                        "contradicting_evidence_ids": con,
                        "confidence": None,
                    }
                ).model_dump(mode="json")
            )

        return {
            "findings": cleaned_findings,
            "contradictions": analysis.contradictions,
        }

    async def evaluate_hypotheses(self, state: InvestigationState) -> dict[str, Any]:
        """Node 7: Update hypothesis statuses strictly backed by retrieved evidence IDs."""
        hypotheses = [Hypothesis.model_validate(h) for h in state.get("hypotheses") or []]
        evidence_by_id = state.get("evidence_by_id") or {}
        if not hypotheses or not evidence_by_id:
            return {"hypotheses": [h.model_dump(mode="json") for h in hypotheses]}

        findings_block = "\n".join(
            f"- {f.get('finding_id')}: {f.get('description')} "
            f"(sup={f.get('supporting_evidence_ids')}, con={f.get('contradicting_evidence_ids')})"
            for f in state.get("findings") or []
        )
        hyp_block = "\n".join(
            f"- {h.hypothesis_id} [{h.status.value}]: {h.statement}" for h in hypotheses
        )
        prompt = EVALUATE_HYPOTHESES_PROMPT.format(
            hypotheses_block=hyp_block,
            findings_block=findings_block or "(none)",
            evidence_block=_format_evidence_map(evidence_by_id),
        )

        try:
            with llm_node_context("investigation:evaluate_hypotheses"):
                eval_out = await invoke_structured(
                    self._get_reasoning_llm(), _HypothesisEvalOutput, prompt
                )
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("evaluate_hypotheses failed safely: %s", exc)
            return {
                "errors": [*(state.get("errors") or []), f"evaluate_hypotheses: {exc}"],
            }

        valid_ids = set(evidence_by_id.keys())
        by_hid = {item.hypothesis_id: item for item in eval_out.evaluations}
        updated: list[dict[str, Any]] = []

        for hyp in hypotheses:
            ev_item = by_hid.get(hyp.hypothesis_id)
            if ev_item is None:
                updated.append(hyp.model_dump(mode="json"))
                continue

            sup = [eid for eid in ev_item.supporting_evidence_ids if eid in valid_ids]
            con = [eid for eid in ev_item.contradicting_evidence_ids if eid in valid_ids]
            status = ev_item.status
            explanation = ev_item.explanation

            # Prevent unsupported promotion to SUPPORTED or REFUTED
            if status == HypothesisStatus.SUPPORTED and not sup:
                status = HypothesisStatus.INCONCLUSIVE
                explanation = (
                    f"{explanation} (Kept INCONCLUSIVE: no valid supporting_evidence_ids.)"
                ).strip()
            elif status == HypothesisStatus.REFUTED and not con:
                status = HypothesisStatus.INCONCLUSIVE
                explanation = (
                    f"{explanation} (Kept INCONCLUSIVE: no valid contradicting_evidence_ids.)"
                ).strip()

            updated.append(
                hyp.model_copy(
                    update={
                        "status": status,
                        "supporting_evidence_ids": sup,
                        "contradicting_evidence_ids": con,
                        "evidence_gaps": ev_item.evidence_gaps,
                        "explanation": explanation,
                    }
                ).model_dump(mode="json")
            )

        return {"hypotheses": updated}

    async def identify_evidence_gaps(self, state: InvestigationState) -> dict[str, Any]:
        """Node 8: Identify unanswered questions and missing evidence for replanning."""
        evidence_by_id = state.get("evidence_by_id") or {}
        if not evidence_by_id:
            return {
                "evidence_gaps": ["No supporting evidence was retrieved from tools."],
                "unresolved_questions": [state.get("question", "")],
            }

        cfg = InvestigationConfig.model_validate(state.get("config") or {})
        if (
            state.get("iteration_count", 0) >= cfg.max_iterations
            or state.get("tool_call_count", 0) >= cfg.max_tool_calls
        ):
            # Budget reached; derive remaining gaps deterministically without an extra LLM call.
            det_gaps: list[str] = []
            for h in state.get("hypotheses") or []:
                for g in h.get("evidence_gaps") or []:
                    if g not in det_gaps:
                        det_gaps.append(str(g))
            return {
                "evidence_gaps": det_gaps,
                "unresolved_questions": [],
            }

        hyp_block = "\n".join(
            f"- {h.get('hypothesis_id')} [{h.get('status')}]: {h.get('statement')} "
            f"(gaps={h.get('evidence_gaps')})"
            for h in state.get("hypotheses") or []
        )
        contradictions_block = "\n".join(state.get("contradictions") or []) or "(none)"
        errors_block = "\n".join(state.get("errors") or []) or "(none)"

        prompt = GAPS_PROMPT.format(
            hypotheses_block=hyp_block or "(none)",
            contradictions_block=contradictions_block,
            evidence_count=len(evidence_by_id),
            errors_block=errors_block,
        )

        try:
            with llm_node_context("investigation:identify_evidence_gaps"):
                gaps_out = await invoke_structured(self._get_planner_llm(), _GapsOutput, prompt)
            return {
                "evidence_gaps": gaps_out.evidence_gaps,
                "unresolved_questions": gaps_out.unresolved_questions,
            }
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("identify_evidence_gaps failed safely: %s", exc)
            return {
                "errors": [*(state.get("errors") or []), f"identify_evidence_gaps: {exc}"],
            }

    async def decide_next_step(self, state: InvestigationState) -> dict[str, Any]:
        """Node 9: Apply conditional stopping and budget rules."""
        has_tools = bool(discover_available_tools(self.registry))
        decision, reason, exhausted = evaluate_stopping_decision(
            state, has_available_tools=has_tools
        )
        logger.info(
            "Investigation decision | id=%s iter=%d calls=%d decision=%s reason=%s",
            state.get("investigation_id"),
            state.get("iteration_count", 0),
            state.get("tool_call_count", 0),
            decision,
            reason,
        )
        return {
            "next_decision": decision,
            "decision_reason": reason,
            "budget_exhausted": exhausted,
        }

    async def ground_investigation_findings(self, state: InvestigationState) -> dict[str, Any]:
        """Node 10: Reuse Stage 5 GroundingEngine on the proposed investigation conclusion."""
        evidence_by_id = state.get("evidence_by_id") or {}
        scope = InvestigationScope.model_validate(
            state.get("scope") or {"objective": state.get("question", "")}
        )
        hyp_block = "\n".join(
            f"- {h.get('hypothesis_id')} [{h.get('status')}]: {h.get('statement')} — "
            f"{h.get('explanation', '')}"
            for h in state.get("hypotheses") or []
        )
        findings_block = "\n".join(
            f"- {f.get('finding_id')}: {f.get('description')} "
            f"(evidence={f.get('supporting_evidence_ids')})"
            for f in state.get("findings") or []
        )
        contradictions_block = "\n".join(state.get("contradictions") or []) or "(none)"
        gaps_block = "\n".join(state.get("evidence_gaps") or []) or "(none)"

        prompt = SYNTHESIZE_REPORT_PROMPT.format(
            question=state.get("question", ""),
            objective=scope.objective,
            budget_exhausted=state.get("budget_exhausted", False),
            decision_reason=state.get("decision_reason", ""),
            hypotheses_block=hyp_block or "(none)",
            findings_block=findings_block or "(none)",
            contradictions_block=contradictions_block,
            gaps_block=gaps_block,
            evidence_block=_format_evidence_map(evidence_by_id),
        )

        executive_summary = "Investigation completed."
        proposed_conclusion = ""
        warnings = list(state.get("warnings") or [])

        try:
            with llm_node_context("investigation:synthesize_report"):
                conc = await invoke_structured(
                    self._get_reasoning_llm(), _ConclusionOutput, prompt
                )
            executive_summary = conc.executive_summary
            proposed_conclusion = conc.proposed_conclusion
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("Conclusion synthesis fallback due to: %s", exc)
            warnings.append(f"Conclusion synthesis fallback: {exc}")
            proposed_conclusion = (
                findings_block if findings_block else "Insufficient evidence to form a conclusion."
            )

        engine = GroundingEngine(llm=self._get_grounding_llm())
        with llm_node_context("investigation:ground_findings"):
            grounded = await engine.ground_answer(
                proposed_conclusion,
                list(evidence_by_id.values()),
            )
        if not grounded.grounding_completed:
            warnings.append(
                "Investigation conclusion could not be fully grounded: "
                f"{grounded.grounding_error or 'unknown error'}"
            )

        return {
            "proposed_conclusion": executive_summary,
            "grounding_result": grounded.model_dump(mode="json"),
            "warnings": warnings,
        }

    async def synthesize_investigation_result(self, state: InvestigationState) -> dict[str, Any]:
        """Node 11: Assemble the final structured ``InvestigationReport``."""
        scope = InvestigationScope.model_validate(
            state.get("scope") or {"objective": state.get("question", "")}
        )
        hypotheses = [Hypothesis.model_validate(h) for h in state.get("hypotheses") or []]
        findings = [InvestigationFinding.model_validate(f) for f in state.get("findings") or []]
        evidence_by_id = state.get("evidence_by_id") or {}
        grounding = state.get("grounding_result") or {}

        sup_ids: list[str] = []
        con_ids: list[str] = []
        for h in hypotheses:
            for eid in h.supporting_evidence_ids:
                if eid not in sup_ids:
                    sup_ids.append(eid)
            for eid in h.contradicting_evidence_ids:
                if eid not in con_ids:
                    con_ids.append(eid)

        limitations: list[str] = []
        if self.registry.mode == "mock":
            limitations.append(
                "Executed in TOOL_MODE=mock using simulated sample evidence, not live data."
            )
        else:
            unavailable = [
                t.name
                for t in self.registry.list_tools(available_only=False)
                if not t.is_available("real")
            ]
            if unavailable:
                limitations.append(
                    "Unavailable tools in real mode (not searched): "
                    + ", ".join(unavailable)
                    + "."
                )
        if state.get("budget_exhausted"):
            limitations.append(
                f"Investigation stopped due to budget/tool limit: {state.get('decision_reason')}"
            )
        if grounding and not grounding.get("grounding_completed", True):
            limitations.append(
                "Grounding verification did not complete; treat claims as unverified."
            )

        tracker = get_current_audit_tracker()
        usage_summary = tracker.summarize() if tracker is not None else {}
        if usage_summary:
            logger.info(
                "Investigation LLM summary | id=%s calls=%d total_tokens=%d "
                "cached=%d local_ollama=%s",
                state.get("investigation_id", ""),
                usage_summary.get("total_calls", 0),
                usage_summary.get("total_tokens", 0),
                usage_summary.get("cached_calls", 0),
                usage_summary.get("used_local_ollama", False),
            )

        report = InvestigationReport(
            investigation_id=state.get("investigation_id", ""),
            question=state.get("question", ""),
            objective=scope.objective,
            executive_summary=state.get("proposed_conclusion") or scope.objective,
            hypotheses=hypotheses,
            findings=findings,
            evidence_ids=list(evidence_by_id.keys()),
            evidence=list(evidence_by_id.values()),
            supporting_evidence_ids=sup_ids,
            contradicting_evidence_ids=con_ids,
            contradictions=list(state.get("contradictions") or []),
            evidence_gaps=list(state.get("evidence_gaps") or []),
            unresolved_questions=list(state.get("unresolved_questions") or []),
            iterations_completed=state.get("iteration_count", 0),
            tool_calls_executed=state.get("tool_call_count", 0),
            budget_exhausted=bool(state.get("budget_exhausted", False)),
            grounded_conclusion=str(grounding.get("final_answer", "")),
            grounding_summary={
                "grounding_completed": grounding.get("grounding_completed", False),
                "claims_count": len(grounding.get("claims") or []),
                "evidence_gaps": grounding.get("evidence_gaps") or [],
                "unresolved_claims": grounding.get("unresolved_claims") or [],
            },
            limitations=limitations,
            errors=list(state.get("errors") or []),
            warnings=list(state.get("warnings") or []),
            llm_usage=usage_summary,
        )

        return {"final_report": report.model_dump(mode="json")}
