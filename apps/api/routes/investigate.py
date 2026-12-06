"""Investigation, evidence lookup, and source catalog/upload endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field

from apps.api.dependencies import (
    get_evidence_cache,
    get_investigation_graph,
    get_investigations_store,
    get_tool_registry,
)
from apps.api.services.streaming import format_sse_event
from core.agents.investigation.config import (
    InvestigationConfig,
    investigation_recursion_limit,
)
from core.agents.investigation.models import build_failure_report
from core.agents.tool_registry import ToolRegistry

logger = logging.getLogger(__name__)

router = APIRouter()

_INVESTIGATION_NODES = {
    "initialize_investigation",
    "understand_question",
    "explore_data",
    "generate_hypotheses",
    "plan_investigation",
    "execute_investigation_tools",
    "pivot_on_entities",
    "refine_hypotheses",
    "analyze_evidence",
    "evaluate_hypotheses",
    "identify_evidence_gaps",
    "decide_next_step",
    "answer_question",
    "ground_investigation_findings",
    "synthesize_investigation_result",
}


class InvestigateRequest(BaseModel):
    """Request payload for ``POST /api/investigate``."""

    question: str = Field(..., min_length=1, max_length=2000)
    depth: int = Field(default=3, ge=1, le=7)


def _map_hypothesis_for_frontend(
    raw: dict[str, Any],
    evidence_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from core.agents.investigation.helpers import compute_hypothesis_confidence

    status_str = str(raw.get("status", "OPEN")).lower()
    verdict_map = {
        "supported": "supported",
        "refuted": "refuted",
        "inconclusive": "inconclusive",
        "open": "untested",
    }
    verdict = verdict_map.get(status_str, "inconclusive")
    sup = list(raw.get("supporting_evidence_ids") or [])
    con = list(raw.get("contradicting_evidence_ids") or [])
    raw_conf = raw.get("confidence")
    confidence = (
        float(raw_conf)
        if isinstance(raw_conf, (int, float))
        else compute_hypothesis_confidence(sup, con, evidence_by_id or {})
    )
    return {
        "id": str(raw.get("hypothesis_id", "")),
        "statement": str(raw.get("statement", "")),
        "predictions": [],
        "verdict": verdict,
        "confidence": confidence,
        "supporting": sup,
        "refuting": con,
        "alternatives": list(raw.get("evidence_gaps") or []),
    }


def _map_evidence_for_frontend(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": str(raw.get("evidence_id", "")),
        "source_type": str(raw.get("source_type", "DOC")),
        "source_ref": str(raw.get("source_ref") or raw.get("source_id") or ""),
        "locator": str(raw.get("locator", "")),
        "citation": str(raw.get("citation", "")),
        "text": str(raw.get("text") or raw.get("content") or ""),
        "timestamp": raw.get("timestamp"),
        "entities": list(raw.get("entities") or []),
        "score": float(raw.get("score", 0.0) or 0.0),
        "metadata": dict(raw.get("metadata") or {}),
    }


def _map_report_for_frontend(raw_report: dict[str, Any]) -> dict[str, Any]:
    raw_evidence = list(raw_report.get("evidence") or [])
    ev_by_id = {
        str(e.get("evidence_id", "")): e for e in raw_evidence if e.get("evidence_id")
    }
    hypotheses = [
        _map_hypothesis_for_frontend(h, ev_by_id)
        for h in (raw_report.get("hypotheses") or [])
    ]
    evidence = [
        _map_evidence_for_frontend(e)
        for e in raw_evidence
        if not str(e.get("text") or e.get("content") or "").strip().lower().startswith("grounded record from")
    ]
    direct_answer = raw_report.get("direct_answer")
    if isinstance(direct_answer, dict):
        direct_answer = dict(direct_answer)
        for key in ("headline", "items"):
            if isinstance(direct_answer.get(key), list):
                direct_answer[key] = [
                    it for it in direct_answer[key]
                    if not (isinstance(it, dict) and str(it.get("value") or "").strip().lower().startswith("grounded record from"))
                ]
        if isinstance(direct_answer.get("supporting"), list):
            direct_answer["supporting"] = [
                sup for sup in direct_answer["supporting"]
                if not (isinstance(sup, dict) and str(sup.get("text") or "").strip().lower().startswith("grounded record from"))
            ]
    findings = list(raw_report.get("findings") or [])
    question_text = str(raw_report.get("question") or "")
    is_factual_q = bool(
        re.match(r"^\s*(?:which|who|how much|what)\b", question_text, re.IGNORECASE)
    )
    ranked_causes = (
        []
        if is_factual_q
        else [str(f.get("description", "")) for f in findings if f.get("description")]
    )
    conclusion = str(
        raw_report.get("grounded_conclusion") or raw_report.get("executive_summary") or ""
    )

    # Collect primary entity tokens from direct_answer to scope timeline
    da = raw_report.get("direct_answer") or {}
    da_blob = json.dumps(da, default=str) if isinstance(da, dict) else ""
    primary_tokens = set(re.findall(r"\b(?:CR|PAY|EMP|EM|SL)-\d+\b", da_blob))

    raw_tl = list(raw_report.get("timeline") or [])
    timeline: list[dict[str, str]] = []
    if raw_tl:
        for entry in raw_tl:
            if isinstance(entry, dict) and ("ts" in entry or "timestamp_utc" in entry):
                raw_ts = str(entry.get("ts") or entry.get("timestamp_utc") or "")
                ts_fmt = (
                    f"{raw_ts[:10]} {raw_ts[11:16]} UTC"
                    if len(raw_ts) >= 16 and "T" in raw_ts
                    else raw_ts
                )
                summary_txt = str(
                    entry.get("event") or entry.get("summary") or entry.get("message") or ""
                ).strip()
                cit = str(entry.get("citation") or entry.get("source_locator") or "").strip()
                if cit and cit not in summary_txt:
                    summary_txt = f"{summary_txt} {cit}".strip()
                if summary_txt and not summary_txt.startswith("{"):
                    timeline.append({"ts": ts_fmt, "event": summary_txt[:180]})
    if not timeline:
        # Include structured timestamps from primary SQL rows (e.g., paid_at, created_at)
        sql_tl_candidates: list[dict[str, str]] = []
        for e in evidence:
            if str(e.get("source_type") or "").upper() != "SQL":
                continue
            cit = str(e.get("citation") or "").strip()
            txt = str(e.get("text") or "")
            if primary_tokens and not any(tok in f"{cit} {txt}" for tok in primary_tokens):
                continue
            m_ts = re.search(r"(?:paid_at|created_at|timestamp(?:_utc)?)=(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)", txt)
            if m_ts:
                raw_ts = m_ts.group(1)
                sql_tl_candidates.append(
                    {
                        "timestamp": raw_ts,
                        "citation": cit,
                        "text": txt,
                    }
                )

        timestamped = [e for e in evidence if e.get("timestamp")] + sql_tl_candidates
        if primary_tokens:
            # Exclude alias-only hits; require primary ID in text or citation
            id_only_tokens = {t for t in primary_tokens if re.match(r"^(?:CR|PAY|INC|OVR|STR)-\d+$", t)} or primary_tokens
            scoped_ts = [
                e
                for e in timestamped
                if any(tok in f"{e.get('citation', '')} {e.get('text', '')}" for tok in id_only_tokens)
            ]
            if scoped_ts:
                timestamped = scoped_ts
        timestamped.sort(key=lambda item: str(item.get("timestamp") or ""))
        seen_tl: set[str] = set()
        for e in timestamped:
            if len(timeline) >= 12:
                break
            raw_ts = str(e.get("timestamp") or "")
            ts_fmt = (
                f"{raw_ts[:10]} {raw_ts[11:16]} UTC"
                if len(raw_ts) >= 16 and "T" in raw_ts
                else raw_ts
            )
            cit = str(e.get("citation") or "").strip()
            if cit and cit in seen_tl:
                continue
            if cit:
                seen_tl.add(cit)
            words = str(e.get("text") or "").split()
            txt = ""
            for w in words:
                if len(txt) + len(w) + 1 > 160:
                    break
                txt = f"{txt} {w}".strip()
            timeline.append({"ts": ts_fmt, "event": f"{txt} {cit}".strip() if cit else txt})
    timeline = timeline[:12]

    from core.agents.investigation.citations import normalize_citations

    raw_gaps = list(raw_report.get("evidence_gaps") or [])
    internal_prefixes = ("Dropped ", "Removed ", "LLM ")
    processing_words = ("fallback", "retry", "degraded", "provider", "unavailable", "rate limit")

    is_failed_report = str(raw_report.get("status") or "") == "failed"

    def _is_processing_note(msg: str) -> bool:
        s = str(msg).strip()
        if s.startswith(internal_prefixes):
            return True
        if is_failed_report:
            return False
        low = s.lower()
        return any(w in low for w in processing_words)

    real_gaps = [str(g) for g in raw_gaps if not _is_processing_note(str(g))]
    processing_notes = [
        str(n)
        for n in [
            *raw_gaps,
            *(raw_report.get("limitations") or []),
            *(raw_report.get("warnings") or []),
        ]
        if _is_processing_note(str(n))
    ]
    run_notes = [
        str(n)
        for n in (raw_report.get("limitations") or [])
        if not _is_processing_note(str(n))
    ]

    # Strip any internal IDs from all user-visible text fields
    summary_text, _ = normalize_citations(str(raw_report.get("executive_summary") or ""), ev_by_id)
    conclusion, _ = normalize_citations(conclusion, ev_by_id)
    for h in hypotheses:
        h["statement"], _ = normalize_citations(str(h.get("statement") or ""), ev_by_id)
    ranked_causes = [normalize_citations(str(rc), ev_by_id)[0] for rc in ranked_causes]
    for tl in timeline:
        tl["event"], _ = normalize_citations(str(tl.get("event") or ""), ev_by_id)
    if isinstance(direct_answer, dict):
        if direct_answer.get("summary"):
            direct_answer["summary"], _ = normalize_citations(str(direct_answer["summary"]), ev_by_id)
        for key in ("headline", "items"):
            if isinstance(direct_answer.get(key), list):
                for it in direct_answer[key]:
                    if isinstance(it, dict) and it.get("value"):
                        it["value"], _ = normalize_citations(str(it["value"]), ev_by_id)
        if isinstance(direct_answer.get("supporting"), list):
            for sup in direct_answer["supporting"]:
                if isinstance(sup, dict) and sup.get("text"):
                    sup["text"], _ = normalize_citations(str(sup["text"]), ev_by_id)
        if isinstance(direct_answer.get("gaps"), list):
            direct_answer["gaps"] = [
                str(g) for g in direct_answer["gaps"] if not _is_processing_note(str(g))
            ]

    diagnostics = dict(raw_report.get("diagnostics") or {})
    if processing_notes:
        diagnostics["notes"] = list(dict.fromkeys([*(diagnostics.get("notes") or []), *processing_notes]))

    policy_checks = [
        str(p)
        for p in (
            raw_report.get("policy_checks")
            or (direct_answer or {}).get("policy_checks")
            or []
        )
        if not str(p).strip().lower().startswith("grounded record from")
    ]
    raw_contradictions = [
        str(c)
        for c in (raw_report.get("contradictions") or [])
        if str(c).strip() and not re.search(r"\b\d+\s+pairs?\b", str(c), re.I)
    ]
    if not raw_contradictions:
        checks_ran = any(
            not p.lower().startswith("policy comparison not checked")
            for p in policy_checks
        )
        raw_contradictions = ["none"] if checks_ran else ["not checked"]

    return {
        "title": str(raw_report.get("objective") or raw_report.get("question") or "Investigation"),
        "summary": summary_text,
        "status": str(raw_report.get("status") or "completed"),
        "status_detail": str(raw_report.get("status_detail") or ""),
        "synthesis_completed": bool(raw_report.get("synthesis_completed", True)),
        "providers_unavailable": bool(raw_report.get("providers_unavailable", False)),
        "hypotheses": hypotheses,
        "ranked_root_causes": ranked_causes,
        "recommendations": [],
        "limitations": list(dict.fromkeys(run_notes)),
        "direct_answer": direct_answer,
        "tool_mode": str(raw_report.get("tool_mode") or "real"),
        "data_ready": bool(raw_report.get("data_ready", True)),
        "degraded_local_model": bool(raw_report.get("degraded_local_model", False)),
        "timeline": timeline,
        "policy_checks": policy_checks,
        "diagnostics": diagnostics,
        "contradictions": raw_contradictions,
        "gaps": real_gaps,
        "errors": list(raw_report.get("errors") or []),
        "warnings": list(raw_report.get("warnings") or []),
        "evidence": evidence,
        "report_markdown": conclusion,
        "llm_usage": dict(raw_report.get("llm_usage") or {}),
    }


@router.post("/api/investigate", tags=["investigate"])
async def start_investigation(
    payload: InvestigateRequest,
    store: dict[str, dict[str, Any]] = Depends(get_investigations_store),  # noqa: B008
) -> dict[str, str]:
    """Create a new investigation run ID for subsequent SSE streaming."""
    run_id = f"run-{uuid4().hex[:12]}"
    store[run_id] = {
        "run_id": run_id,
        "question": payload.question.strip(),
        "depth": payload.depth,
        "status": "accepted",
        "report": None,
        "error": None,
    }
    return {"run_id": run_id, "status": "accepted"}


@router.get("/api/investigate/{run_id}/stream", tags=["investigate"])
async def stream_investigation_run(
    run_id: str,
    request: Request,
    investigation_graph: Any = Depends(get_investigation_graph),  # noqa: B008
    store: dict[str, dict[str, Any]] = Depends(get_investigations_store),  # noqa: B008
    evidence_cache: dict[str, dict[str, Any]] = Depends(get_evidence_cache),  # noqa: B008
) -> StreamingResponse:
    """Stream investigation progress via SSE (`status`, `trace`, `final`, `error` events)."""
    run_entry = store.get(run_id)
    if run_entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Investigation run '{run_id}' not found.",
        )

    cfg = InvestigationConfig(max_iterations=int(run_entry.get("depth", 3))).model_dump()
    recursion_limit = investigation_recursion_limit(int(run_entry.get("depth", 3)))

    def _mark_failed(
        detail: str,
        error: str,
        *,
        raw_report: dict[str, Any] | None = None,
        evidence_gaps: list[str] | None = None,
        unresolved_questions: list[str] | None = None,
        errors: list[str] | None = None,
        warnings: list[str] | None = None,
        providers_unavailable: bool | None = None,
    ) -> dict[str, Any]:
        if raw_report:
            mapped = _map_report_for_frontend(raw_report)
        else:
            report = build_failure_report(
                str(run_entry["question"]),
                investigation_id=run_id,
                error=error,
                status_detail=detail,
                evidence_gaps=evidence_gaps,
                unresolved_questions=unresolved_questions,
                errors=errors,
                warnings=warnings,
                providers_unavailable=providers_unavailable,
            )
            mapped = _map_report_for_frontend(report.model_dump(mode="json"))
        mapped["status"] = "failed"
        if not mapped.get("status_detail"):
            mapped["status_detail"] = detail
        if evidence_gaps:
            mapped["gaps"] = list(dict.fromkeys([*(mapped.get("gaps") or []), *evidence_gaps]))
        if errors:
            mapped["errors"] = list(dict.fromkeys([*(mapped.get("errors") or []), *errors]))
        if warnings:
            mapped["warnings"] = list(
                dict.fromkeys([*(mapped.get("warnings") or []), *warnings])
            )
        if providers_unavailable is not None:
            mapped["providers_unavailable"] = providers_unavailable
        for ev in mapped.get("evidence") or []:
            eid = str(ev.get("evidence_id", ""))
            if eid:
                evidence_cache[eid] = ev
        run_entry["report"] = mapped
        run_entry["status"] = "failed"
        run_entry["error"] = mapped.get("status_detail") or error
        return mapped

    def _status_event(status_value: str, detail: str = "") -> str:
        return format_sse_event(
            "status",
            {"run_id": run_id, "status": status_value, "detail": detail},
        )

    def _error_event(mapped: dict[str, Any], fallback: str) -> str:
        return format_sse_event(
            "error",
            {
                "run_id": run_id,
                "status": "failed",
                "error": mapped.get("status_detail") or fallback,
                "detail": mapped.get("status_detail") or fallback,
                "gaps": list(mapped.get("gaps") or []),
                "errors": list(mapped.get("errors") or []),
            },
        )

    async def _generator():
        from core.llm.audit import _CURRENT_TRACKER, LLMAuditTracker

        final_state: dict[str, Any] = {}
        audit_token = _CURRENT_TRACKER.set(LLMAuditTracker())
        run_entry["status"] = "running"
        run_entry["error"] = None
        yield _status_event("running")
        stream_iter = investigation_graph.astream_events(
            {
                "investigation_id": run_id,
                "question": run_entry["question"],
                "config": cfg,
            },
            config={"recursion_limit": recursion_limit},
            version="v2",
        )
        try:
            async for event in stream_iter:
                if await request.is_disconnected():
                    return

                kind = event.get("event")
                name = str(event.get("name", ""))
                data = event.get("data") or {}
                ts = datetime.now(UTC).isoformat()

                if kind == "on_chain_start" and name in _INVESTIGATION_NODES:
                    ev_kind = "plan" if name == "plan_investigation" else "thought"
                    yield format_sse_event(
                        "trace",
                        {
                            "run_id": run_id,
                            "step": name,
                            "kind": ev_kind,
                            "payload": {"node": name},
                            "ts": ts,
                        },
                    )
                elif kind == "on_chain_end" and name in _INVESTIGATION_NODES:
                    output = data.get("output")
                    if isinstance(output, dict):
                        final_state.update(output)
                        if name == "plan_investigation":
                            plan = output.get("current_plan") or {}
                            for call in plan.get("tool_calls") or []:
                                yield format_sse_event(
                                    "trace",
                                    {
                                        "run_id": run_id,
                                        "step": f"{call.get('tool_name')}",
                                        "kind": "tool_call",
                                        "payload": {
                                            "tool": call.get("tool_name"),
                                            "query": json.dumps(call.get("arguments") or {}),
                                        },
                                        "ts": ts,
                                    },
                                )
                        elif name == "execute_investigation_tools":
                            for tr in output.get("tool_results") or []:
                                yield format_sse_event(
                                    "trace",
                                    {
                                        "run_id": run_id,
                                        "step": str(tr.get("tool_name", "")),
                                        "kind": "tool_result",
                                        "payload": {
                                            "tool": tr.get("tool_name"),
                                            "evidence_ids": tr.get("evidence_ids") or [],
                                        },
                                        "ts": ts,
                                    },
                                )
                elif kind == "on_chain_end" and name == "LangGraph":
                    output = data.get("output")
                    if isinstance(output, dict):
                        final_state.update(output)

            raw_report = final_state.get("final_report") or {}
            if not raw_report:
                detail = "Investigation completed without producing a final report."
                mapped = _mark_failed(
                    detail,
                    detail,
                    evidence_gaps=list(final_state.get("evidence_gaps") or []),
                    unresolved_questions=list(
                        final_state.get("unresolved_questions") or []
                    ),
                    errors=[detail],
                )
                yield _status_event("failed", detail)
                yield _error_event(mapped, detail)
                return

            run_entry["debug_trace"] = (
                raw_report.get("debug_trace") or final_state.get("debug_trace") or {}
            )
            mapped_report = _map_report_for_frontend(raw_report)
            if str(mapped_report.get("status")) == "failed":
                detail = str(
                    mapped_report.get("status_detail")
                    or "Investigation failed to produce a verified conclusion."
                )
                _mark_failed(
                    detail,
                    detail,
                    raw_report=raw_report,
                    evidence_gaps=list(final_state.get("evidence_gaps") or []),
                    unresolved_questions=list(
                        final_state.get("unresolved_questions") or []
                    ),
                    errors=list(final_state.get("errors") or []),
                    warnings=list(final_state.get("warnings") or []),
                )
                yield _status_event("failed", detail)
                yield _error_event(run_entry["report"], detail)
                return

            for ev in mapped_report.get("evidence") or []:
                eid = str(ev.get("evidence_id", ""))
                if eid:
                    evidence_cache[eid] = ev
            run_entry["report"] = mapped_report
            run_entry["status"] = "completed"
            yield _status_event("completed")
            yield format_sse_event("final", mapped_report)
        except GraphRecursionError as exc:
            logger.error("Investigation SSE hit LangGraph recursion limit: %s", exc)
            detail = (
                "Investigation exceeded the maximum LangGraph recursion limit "
                "before producing a conclusive result."
            )
            mapped = _mark_failed(
                detail,
                f"GraphRecursionError: {exc}",
                evidence_gaps=list(final_state.get("evidence_gaps") or []),
                unresolved_questions=list(final_state.get("unresolved_questions") or []),
                errors=[f"GraphRecursionError: {exc}"],
                providers_unavailable=False,
            )
            yield _status_event("failed", detail)
            yield _error_event(mapped, detail)
        except Exception as exc:
            logger.exception("Investigation SSE failed (%s)", type(exc).__name__)
            detail = (
                "Investigation failed due to an internal error "
                f"({type(exc).__name__})."
            )
            mapped = _mark_failed(
                detail,
                f"{type(exc).__name__}: {exc}",
                evidence_gaps=list(final_state.get("evidence_gaps") or []),
                unresolved_questions=list(final_state.get("unresolved_questions") or []),
                errors=[f"{type(exc).__name__}: {exc}"],
            )
            yield _status_event("failed", detail)
            yield _error_event(mapped, detail)
        finally:
            if run_entry.get("status") not in {"completed", "failed"}:
                run_entry["status"] = "failed"
                run_entry["error"] = run_entry.get("error") or "Investigation stream closed."
            _CURRENT_TRACKER.reset(audit_token)
            aclose = getattr(stream_iter, "aclose", None)
            if callable(aclose):
                await aclose()

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/investigate/{run_id}/report", tags=["investigate"])
async def get_investigation_report_endpoint(
    run_id: str,
    store: dict[str, dict[str, Any]] = Depends(get_investigations_store),  # noqa: B008
) -> dict[str, Any]:
    """Return the report for ``run_id``, including explicit failed reports."""
    run_entry = store.get(run_id)
    if run_entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Investigation run '{run_id}' not found.",
        )

    report = run_entry.get("report")
    if report is not None:
        return report

    run_status = str(run_entry.get("status") or "accepted")
    if run_status in {"accepted", "running"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Report for run '{run_id}' is not available yet; "
                f"investigation status is '{run_status}'."
            ),
        )

    detail = str(run_entry.get("error") or "Investigation did not complete successfully.")
    failure_report = build_failure_report(
        str(run_entry.get("question") or ""),
        investigation_id=run_id,
        error=detail,
        status_detail=detail,
    )
    mapped = _map_report_for_frontend(failure_report.model_dump(mode="json"))
    run_entry["report"] = mapped
    return mapped


@router.get("/api/investigate/{run_id}/debug", tags=["investigate"])
async def get_investigation_debug_endpoint(
    run_id: str,
    store: dict[str, dict[str, Any]] = Depends(get_investigations_store),  # noqa: B008
) -> dict[str, Any]:
    """Return instrumentation and debug trace for ``run_id``."""
    run_entry = store.get(run_id)
    if run_entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Investigation run '{run_id}' not found.",
        )
    report = run_entry.get("report") or {}
    return {
        "run_id": run_id,
        "status": str(run_entry.get("status") or "accepted"),
        "tool_mode": report.get("tool_mode"),
        "data_ready": report.get("data_ready"),
        "degraded_local_model": bool(report.get("degraded_local_model", False)),
        "llm_usage": report.get("llm_usage") or {},
        "debug_trace": run_entry.get("debug_trace") or {},
    }


@router.get("/api/evidence/{evidence_id}", tags=["evidence"])
async def get_evidence_item(
    evidence_id: str,
    evidence_cache: dict[str, dict[str, Any]] = Depends(get_evidence_cache),  # noqa: B008
) -> dict[str, Any]:
    """Retrieve a previously returned Evidence record by ``evidence_id``."""
    item = evidence_cache.get(evidence_id)
    if item is None:
        for candidate in evidence_cache.values():
            if candidate.get("citation") == evidence_id or evidence_id in str(
                candidate.get("citation", "")
            ):
                item = candidate
                break
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evidence '{evidence_id}' not found.",
        )
    return item


_INGEST_SYNC_LOCK = asyncio.Lock()


def _invalidate_runtime_caches() -> None:
    try:
        from core.structured.tools import resolve_entity, search_logs

        if hasattr(resolve_entity, "_index_cache"):
            resolve_entity._index_cache.clear()
        if hasattr(search_logs, "_records_cache"):
            search_logs._records_cache.clear()
    except Exception:
        pass
    try:
        from core.retrieval.dense import _QUERY_VEC_CACHE, close_cached_qdrant_clients

        close_cached_qdrant_clients()
        _QUERY_VEC_CACHE.clear()
    except Exception:
        pass


def _manifest_needs_sync(raw_dir: Path, manifest_path: Path) -> bool:
    raw_files = [p for p in raw_dir.rglob("*") if p.is_file() and not p.name.startswith(".")]
    if not raw_files:
        return False
    if not manifest_path.is_file():
        return True
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) and "entries" in data else (
            data.get("files") if isinstance(data, dict) and "files" in data else data
        )
        if not isinstance(entries, dict):
            entries = {}
    except Exception:
        return True
    known: dict[str, int] = {}
    for k, v in entries.items():
        if isinstance(v, dict):
            rel = str(v.get("relative_path") or k).replace("\\", "/")
            known[rel] = int(v.get("size_bytes") or 0)
    for fpath in raw_files:
        rel = fpath.relative_to(raw_dir).as_posix()
        if rel not in known or known[rel] != fpath.stat().st_size:
            return True
    return False


@router.get("/api/sources", tags=["sources"])
async def list_sources(
    registry: ToolRegistry = Depends(get_tool_registry),  # noqa: B008
) -> list[dict[str, Any]]:
    """List ingested sources, syncing ``data/raw/`` and returning ``[]`` when empty."""
    if registry.mode == "real":
        raw_dir = Path("data/raw")
        raw_files = (
            [p for p in raw_dir.rglob("*") if p.is_file() and not p.name.startswith(".")]
            if raw_dir.is_dir()
            else []
        )
        if not raw_files:
            return []
        manifest_path = Path("data/store/manifest.json")
        if _manifest_needs_sync(raw_dir, manifest_path):
            async with _INGEST_SYNC_LOCK:
                if _manifest_needs_sync(raw_dir, manifest_path):
                    try:
                        from scripts.ingest_all import run_ingestion

                        _invalidate_runtime_caches()
                        await asyncio.to_thread(run_ingestion, raw_dir=raw_dir)
                        _invalidate_runtime_caches()
                    except Exception as exc:
                        logger.warning("Auto-sync ingestion failed: %s", exc)

    result = await registry.aexecute("get_source_catalog", {})
    raw_sources = (result.data or {}).get("sources") or []
    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_sources, start=1):
        items.append(
            {
                "id": str(entry.get("source_id", f"src-{idx}")),
                "name": str(
                    entry.get("relative_path") or entry.get("source_id") or f"source-{idx}"
                ),
                "sizeBytes": int(entry.get("size_bytes", 0) or 0),
                "detectedType": str(entry.get("source_type", "DOC")).upper(),
                "status": "ready",
                "progress": 100,
                "uploadedAt": str(entry.get("ingested_at", "")),
            }
        )
    return items


@router.post("/api/sources/upload", tags=["sources"])
async def upload_source_file(
    file: UploadFile = File(...),  # noqa: B008
    registry: ToolRegistry = Depends(get_tool_registry),  # noqa: B008
) -> dict[str, Any]:
    """Save an uploaded source file to ``data/raw/`` and ingest in real mode."""
    filename = Path(file.filename or "uploaded_source.txt").name
    raw_dir = Path("data/raw")
    raw_dir.mkdir(parents=True, exist_ok=True)
    target_path = raw_dir / filename

    content = await file.read()
    target_path.write_bytes(content)

    if registry.mode == "real":
        try:
            from scripts.ingest_all import run_ingestion

            async with _INGEST_SYNC_LOCK:
                _invalidate_runtime_caches()
                await asyncio.to_thread(run_ingestion, raw_dir=raw_dir)
                _invalidate_runtime_caches()
        except Exception as exc:
            logger.error("Ingestion failed for uploaded file '%s': %s", filename, exc)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"File saved but ingestion failed: {exc}",
            ) from exc

    lower = filename.lower()
    detected = (
        "SQL"
        if lower.endswith((".csv", ".db", ".sqlite", ".duckdb"))
        else "EMAIL"
        if lower in {"emails.json", "emails.jsonl"} or lower.endswith((".eml", ".mbox"))
        else "SLACK"
        if lower in {"messages.json", "messages.jsonl"} or "slack" in lower
        else "LOG"
        if lower.endswith((".log", ".json", ".jsonl"))
        else "DOC"
    )
    return {
        "id": f"src-{uuid4().hex[:8]}",
        "name": filename,
        "sizeBytes": len(content),
        "detectedType": detected,
        "status": "ready",
        "progress": 100,
        "uploadedAt": datetime.now(UTC).isoformat(),
    }
