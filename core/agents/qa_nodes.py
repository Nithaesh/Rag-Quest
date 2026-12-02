"""Modular node implementations for the Stage 3 LangGraph Q&A workflow."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import ValidationError

from core.agents.grounding.grounding_engine import GroundingEngine
from core.agents.qa_router import select_tools_for_classification
from core.agents.qa_state import QAResponse, QAState, QuestionClassification
from core.agents.tool_errors import ToolError
from core.agents.tool_registry import ToolRegistry
from core.llm.exceptions import LLMError
from core.llm.factory import get_llm

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_IGNORED_BRACKET_TAGS = {"SIMULATED", "MOCK", "REDACTED"}
_CITATION_PATTERN = re.compile(r"\[([^\[\]\n]+)\](?!\()|【([^【】\n]+)】")


def _load_prompt(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8")


def _extract_json_object(raw_text: str) -> str:
    """Extract a JSON object from raw model output, stripping Markdown fences if present."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1)
    brace_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if brace_match:
        return brace_match.group(0)
    return cleaned


def _parse_classification_text(raw_text: str) -> QuestionClassification:
    json_str = _extract_json_object(raw_text)
    return QuestionClassification.model_validate_json(json_str)


def _format_evidence_block(evidence: list[dict[str, Any]]) -> str:
    if not evidence:
        return "(no evidence retrieved)"
    lines: list[str] = []
    for idx, item in enumerate(evidence, start=1):
        lines.append(
            f"{idx}. citation=[{item.get('citation', '')}] | "
            f"evidence_id={item.get('evidence_id', '')} | "
            f"source={item.get('source_type', '')}:{item.get('source_id', '')}\n"
            f"   content: {item.get('content', '')}"
        )
    return "\n".join(lines)


def _format_tool_summaries(tool_results: list[dict[str, Any]]) -> str:
    if not tool_results:
        return "(no tool results)"
    lines: list[str] = []
    for res in tool_results:
        tool_name = res.get("tool_name", "unknown")
        success = res.get("success", False)
        if success:
            data_preview = json.dumps(res.get("data", {}), default=str)
            if len(data_preview) > 500:
                data_preview = data_preview[:500] + "..."
            lines.append(f"- {tool_name} (mode={res.get('mode')}): {data_preview}")
        else:
            lines.append(f"- {tool_name} FAILED: {res.get('error', 'unknown error')}")
    return "\n".join(lines)


class QANodeSuite:
    """Encapsulates Stage 3 Q&A graph nodes using injected LLM factory and ToolRegistry."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        fast_llm: BaseChatModel | None = None,
        reasoning_llm: BaseChatModel | None = None,
        grounding_llm: BaseChatModel | None = None,
    ) -> None:
        self.registry = registry
        self._fast_llm = fast_llm
        self._reasoning_llm = reasoning_llm
        self._grounding_llm = grounding_llm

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
        return self._get_reasoning_llm()

    async def classify_question(self, state: QAState) -> dict[str, Any]:
        """Node 1: Classify the user question into a category and source list."""
        question = (state.get("question") or "").strip()
        if not question:
            return {
                "query_type": "general_or_unsupported",
                "status": "unsupported",
                "warnings": ["Empty question provided."],
            }

        prompt = _load_prompt("classification.txt").format(question=question)
        llm = self._get_fast_llm()
        classification: QuestionClassification | None = None
        structured_error: Exception | None = None

        try:
            structured_llm = llm.with_structured_output(QuestionClassification)
            parsed = await structured_llm.ainvoke(prompt)
            if isinstance(parsed, QuestionClassification):
                classification = parsed
            elif isinstance(parsed, dict):
                classification = QuestionClassification.model_validate(parsed)
        except LLMError as exc:
            # If provider failed only because structured output / bind_tools isn't supported,
            # fall back to JSON text parsing; otherwise fail cleanly without hiding LLM errors.
            if "NotImplementedError" not in str(exc):
                logger.error("Question classification LLM call failed: %s", exc)
                return {
                    "query_type": "general_or_unsupported",
                    "status": "failed",
                    "errors": [*(state.get("errors") or []), f"classification: {exc}"],
                }
            structured_error = exc
        except (NotImplementedError, OutputParserException, ValidationError, ValueError) as exc:
            structured_error = exc

        if classification is None:
            logger.debug(
                "Structured output unavailable (%s); falling back to JSON parsing.",
                structured_error,
            )
            fallback_prompt = (
                f"{prompt}\n\n"
                "Respond ONLY with valid JSON matching keys: "
                "category, relevant_sources, reasoning, requires_multi_source, entity_hints."
            )
            try:
                raw_msg = await llm.ainvoke(fallback_prompt)
                classification = _parse_classification_text(raw_msg.text)
            except (LLMError, ValidationError, ValueError) as exc:
                logger.error("Classification fallback failed: %s", exc)
                return {
                    "query_type": "general_or_unsupported",
                    "status": "failed",
                    "errors": [*(state.get("errors") or []), f"classification: {exc}"],
                }

        logger.info(
            "Question classified | category=%s multi_source=%s sources=%s",
            classification.category,
            classification.requires_multi_source,
            classification.relevant_sources,
        )
        return {
            "query_type": classification.category,
            "classification": classification.model_dump(mode="json"),
            "status": "pending",
        }

    async def route_tools(self, state: QAState) -> dict[str, Any]:
        """Node 2: Select registered tools and construct validated arguments."""
        classification = QuestionClassification.model_validate(state["classification"])
        selected_tools, tool_inputs, route_warnings = select_tools_for_classification(
            state["question"],
            classification,
            self.registry,
        )
        warnings = [*(state.get("warnings") or []), *route_warnings]
        logger.info("Tools routed | selected=%s mode=%s", selected_tools, self.registry.mode)
        return {
            "selected_tools": selected_tools,
            "tool_inputs": tool_inputs,
            "warnings": warnings,
        }

    async def execute_tools(self, state: QAState) -> dict[str, Any]:
        """Node 3: Execute selected tools through the central ToolRegistry."""
        selected = state.get("selected_tools") or []
        tool_inputs = state.get("tool_inputs") or {}
        results: list[dict[str, Any]] = []
        errors: list[str] = list(state.get("errors") or [])
        resolved_entity_id: str | None = None

        for tool_name in selected:
            args = dict(tool_inputs.get(tool_name) or {})
            if tool_name == "build_timeline" and resolved_entity_id is not None:
                # Prefer canonical entity ID returned by resolve_entity if available
                current_ids = args.get("entity_ids") or []
                if current_ids == [state.get("question")] or not current_ids:
                    args["entity_ids"] = [resolved_entity_id]

            try:
                result = await self.registry.aexecute(tool_name, args, raise_on_error=True)
            except ToolError as exc:
                logger.warning("Tool '%s' failed during Q&A execution: %s", tool_name, exc)
                errors.append(f"{tool_name}: {exc}")
                continue

            if not result.success and result.error:
                errors.append(f"{tool_name}: {result.error}")

            if (
                tool_name == "resolve_entity"
                and result.success
                and isinstance(result.data, dict)
            ):
                entity_obj = result.data.get("entity")
                if isinstance(entity_obj, dict) and entity_obj.get("entity_id"):
                    resolved_entity_id = str(entity_obj["entity_id"])

            results.append(result.model_dump(mode="json"))

        return {
            "tool_results": results,
            "errors": errors,
        }

    async def organize_evidence(self, state: QAState) -> dict[str, Any]:
        """Node 4: Collect, preserve, and deduplicate evidence returned by tools."""
        tool_results = state.get("tool_results") or []
        organized: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        sources_used: list[str] = []

        for result in tool_results:
            for item in result.get("evidence") or []:
                ev_id = str(item.get("evidence_id", ""))
                citation = str(item.get("citation", ""))
                dedup_key = (ev_id, citation)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                organized.append(item)

                source_label = f"{item.get('source_type', 'unknown')}:{item.get('source_id', '')}"
                if source_label not in sources_used:
                    sources_used.append(source_label)

        return {
            "evidence": organized,
            "sources_used": sources_used,
        }

    async def synthesize_answer(self, state: QAState) -> dict[str, Any]:
        """Node 5: Synthesize a grounded answer from retrieved tool outputs and evidence."""
        evidence = state.get("evidence") or []
        tool_results = state.get("tool_results") or []
        invalid_citations = state.get("invalid_citations") or []
        revision_count = state.get("revision_count", 0)

        revision_instruction = ""
        if invalid_citations:
            revision_count += 1
            bad_list = ", ".join(f"[{c}]" for c in invalid_citations)
            revision_instruction = (
                "\nREVISION REQUIRED:\n"
                f"Your previous draft included unsupported citation references: {bad_list}. "
                "Rewrite the answer using ONLY exact citation strings from the Retrieved "
                "Evidence list above, or remove claims lacking supported citations."
            )

        prompt = _load_prompt("answer_synthesis.txt").format(
            question=state["question"],
            tool_summaries=_format_tool_summaries(tool_results),
            evidence_block=_format_evidence_block(evidence),
            revision_instruction=revision_instruction,
        )

        llm = self._get_reasoning_llm()
        try:
            response = await llm.ainvoke(prompt)
            draft_text = response.text.strip()
        except LLMError as exc:
            logger.error("Answer synthesis LLM call failed: %s", exc)
            return {
                "draft_answer": "",
                "answer": "Unable to generate an answer because the LLM request failed.",
                "status": "failed",
                "errors": [*(state.get("errors") or []), f"synthesis: {exc}"],
                "revision_count": revision_count,
            }

        return {
            "draft_answer": draft_text,
            "revision_count": revision_count,
        }

    async def check_citations(self, state: QAState) -> dict[str, Any]:
        """Node 6: Lightweight integrity check of citation references against retrieved evidence."""
        if state.get("status") == "failed":
            return {"invalid_citations": []}

        draft = state.get("draft_answer") or ""
        evidence = state.get("evidence") or []
        valid_refs = {
            str(item.get("citation", "")).strip()
            for item in evidence
            if item.get("citation")
        } | {
            str(item.get("evidence_id", "")).strip()
            for item in evidence
            if item.get("evidence_id")
        }

        raw_matches = _CITATION_PATTERN.findall(draft)
        raw_refs = [m[0] or m[1] for m in raw_matches]
        valid_found: list[str] = []
        invalid_found: list[str] = []

        for raw_ref in raw_refs:
            token = raw_ref.strip()
            if token.upper() in _IGNORED_BRACKET_TAGS:
                continue
            if token in valid_refs:
                if token not in valid_found:
                    valid_found.append(token)
                continue

            # Support comma-separated citations inside one bracket if all parts are valid
            parts = [p.strip() for p in token.split(",") if p.strip()]
            if len(parts) > 1 and all(part in valid_refs for part in parts):
                for part in parts:
                    if part not in valid_found:
                        valid_found.append(part)
            elif token not in invalid_found:
                invalid_found.append(token)

        revision_count = state.get("revision_count", 0)
        warnings = list(state.get("warnings") or [])

        # Allow at most 1 revision; if still invalid afterward, strip unsupported brackets safely
        if invalid_found and revision_count >= 1:
            cleaned = draft
            for bad_ref in invalid_found:
                cleaned = cleaned.replace(f"[{bad_ref}]", "").replace(f"【{bad_ref}】", "")
            cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
            warnings.append(
                "Removed unsupported citation reference(s) after revision limit: "
                + ", ".join(invalid_found)
            )
            return {
                "answer": cleaned,
                "citations": valid_found,
                "invalid_citations": [],
                "warnings": warnings,
            }

        return {
            "answer": draft,
            "citations": valid_found,
            "invalid_citations": invalid_found,
            "warnings": warnings,
        }

    async def ground_claims(self, state: QAState) -> dict[str, Any]:
        """Stage 5 node: Extract claims, match evidence, assess grounding, and build answer."""
        if state.get("status") == "failed":
            return {}

        answer_text = state.get("answer") or state.get("draft_answer") or ""
        evidence = state.get("evidence") or []
        warnings = list(state.get("warnings") or [])

        engine = GroundingEngine(llm=self._get_grounding_llm())
        grounded = await engine.ground_answer(answer_text, evidence)

        if not grounded.grounding_completed:
            warnings.append(
                f"Answer could not be fully grounded: {grounded.grounding_error or 'unknown error'}"
            )

        return {
            "answer": grounded.final_answer,
            "claims": [c.model_dump(mode="json") for c in grounded.claims],
            "evidence_gaps": grounded.evidence_gaps,
            "grounded_answer": grounded.model_dump(mode="json"),
            "warnings": warnings,
        }

    async def handle_unsupported(self, state: QAState) -> dict[str, Any]:
        """Controlled exit path for general or out-of-scope questions."""
        reasoning = (state.get("classification") or {}).get("reasoning", "")
        note = f" ({reasoning})" if reasoning else ""
        answer = (
            "This question is general or outside the supported enterprise investigation tools"
            f"{note}. Please ask about documents, emails/Slack messages, structured SQL data, "
            "system logs, entities, or timelines."
        )
        return {
            "answer": answer,
            "citations": [],
            "invalid_citations": [],
            "status": "unsupported",
        }

    async def handle_insufficient_evidence(self, state: QAState) -> dict[str, Any]:
        """Controlled exit path when tool execution fails or returns no evidence."""
        errors = state.get("errors") or []
        tool_results = state.get("tool_results") or []

        if errors and not tool_results:
            status = "failed"
            answer = (
                "Unable to retrieve supporting evidence because tool execution failed: "
                + "; ".join(errors)
            )
        else:
            status = "insufficient_evidence"
            answer = (
                "Insufficient evidence was retrieved to answer this question reliably. "
                "No factual claims can be verified from the current tool outputs."
            )

        return {
            "answer": answer,
            "citations": [],
            "invalid_citations": [],
            "status": status,
        }

    async def finalize(self, state: QAState) -> dict[str, Any]:
        """Node 7: Build the structured QAResponse envelope."""
        evidence = state.get("evidence") or []
        tool_results = state.get("tool_results") or []
        errors = state.get("errors") or []
        warnings = list(state.get("warnings") or [])

        status = state.get("status") or "pending"
        if status == "pending":
            status = "completed"

        if errors and status == "completed":
            warnings.append("Some tools reported errors; answer reflects available evidence only.")

        qa_response = QAResponse(
            question=state.get("question", ""),
            answer=state.get("answer") or state.get("draft_answer") or "",
            query_type=state.get("query_type", "general_or_unsupported"),
            citations=state.get("citations") or [],
            evidence_ids=[str(item.get("evidence_id", "")) for item in evidence],
            evidence=evidence,
            sources_used=state.get("sources_used") or [],
            tools_executed=[str(res.get("tool_name", "")) for res in tool_results],
            claims=state.get("claims") or [],
            evidence_gaps=state.get("evidence_gaps") or [],
            status=status,
            warnings=warnings,
            errors=errors,
        )
        return {
            "status": qa_response.status,
            "answer": qa_response.answer,
            "warnings": qa_response.warnings,
            "response": qa_response.model_dump(mode="json"),
        }
