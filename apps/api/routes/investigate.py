"""Investigation, evidence lookup, and source catalog/upload endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from apps.api.dependencies import (
    get_evidence_cache,
    get_investigation_graph,
    get_investigations_store,
    get_tool_registry,
)
from apps.api.services.streaming import format_sse_event
from core.agents.investigation.config import InvestigationConfig
from core.agents.tool_registry import ToolRegistry

logger = logging.getLogger(__name__)

router = APIRouter()

_INVESTIGATION_NODES = {
    "initialize_investigation",
    "understand_question",
    "generate_hypotheses",
    "plan_investigation",
    "execute_investigation_tools",
    "analyze_evidence",
    "evaluate_hypotheses",
    "identify_evidence_gaps",
    "decide_next_step",
    "ground_investigation_findings",
    "synthesize_investigation_result",
}


class InvestigateRequest(BaseModel):
    """Request payload for ``POST /api/investigate``."""

    question: str = Field(..., min_length=1, max_length=2000)
    depth: int = Field(default=3, ge=1, le=7)


def _map_hypothesis_for_frontend(raw: dict[str, Any]) -> dict[str, Any]:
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
    confidence = 0.8 if verdict == "supported" else 0.75 if verdict == "refuted" else 0.45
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
    hypotheses = [
        _map_hypothesis_for_frontend(h) for h in (raw_report.get("hypotheses") or [])
    ]
    evidence = [
        _map_evidence_for_frontend(e) for e in (raw_report.get("evidence") or [])
    ]
    findings = list(raw_report.get("findings") or [])
    ranked_causes = [
        str(f.get("description", "")) for f in findings if f.get("description")
    ]
    conclusion = str(
        raw_report.get("grounded_conclusion") or raw_report.get("executive_summary") or ""
    )
    timeline = list(raw_report.get("timeline") or [])
    if not timeline:
        timestamped = [e for e in evidence if e.get("timestamp")]
        timestamped.sort(key=lambda item: str(item.get("timestamp") or ""))
        timeline = [
            {
                "ts": str(e["timestamp"]),
                "event": f"{e['text']} ({e['citation']})" if e.get("citation") else str(e["text"]),
            }
            for e in timestamped
        ]
    return {
        "title": str(raw_report.get("objective") or raw_report.get("question") or "Investigation"),
        "summary": str(raw_report.get("executive_summary") or ""),
        "hypotheses": hypotheses,
        "ranked_root_causes": ranked_causes,
        "recommendations": list(raw_report.get("limitations") or []),
        "timeline": timeline,
        "contradictions": list(raw_report.get("contradictions") or []),
        "gaps": list(raw_report.get("evidence_gaps") or []),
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
        "report": None,
    }
    return {"run_id": run_id}


@router.get("/api/investigate/{run_id}/stream", tags=["investigate"])
async def stream_investigation_run(
    run_id: str,
    request: Request,
    investigation_graph: Any = Depends(get_investigation_graph),  # noqa: B008
    store: dict[str, dict[str, Any]] = Depends(get_investigations_store),  # noqa: B008
    evidence_cache: dict[str, dict[str, Any]] = Depends(get_evidence_cache),  # noqa: B008
) -> StreamingResponse:
    """Stream real Stage 6 investigation progress via SSE (`trace` and `final` events)."""
    run_entry = store.get(run_id)
    if run_entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Investigation run '{run_id}' not found.",
        )

    cfg = InvestigationConfig(max_iterations=int(run_entry.get("depth", 3))).model_dump()

    async def _generator():
        from core.llm.audit import _CURRENT_TRACKER, LLMAuditTracker

        final_state: dict[str, Any] = {}
        audit_token = _CURRENT_TRACKER.set(LLMAuditTracker())
        stream_iter = investigation_graph.astream_events(
            {
                "investigation_id": run_id,
                "question": run_entry["question"],
                "config": cfg,
            },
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
            mapped_report = _map_report_for_frontend(raw_report)
            for ev in mapped_report.get("evidence") or []:
                eid = str(ev.get("evidence_id", ""))
                if eid:
                    evidence_cache[eid] = ev
            run_entry["report"] = mapped_report
            yield format_sse_event("final", mapped_report)
        except Exception as exc:
            logger.error("Investigation SSE failed (%s)", type(exc).__name__)
            yield format_sse_event(
                "error",
                {"run_id": run_id, "error": "Investigation stream failed."},
            )
        finally:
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
    """Return the completed report for ``run_id``."""
    run_entry = store.get(run_id)
    if run_entry is None or run_entry.get("report") is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Report for run '{run_id}' is not available.",
        )
    return run_entry["report"]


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


@router.get("/api/sources", tags=["sources"])
async def list_sources(
    registry: ToolRegistry = Depends(get_tool_registry),  # noqa: B008
) -> list[dict[str, Any]]:
    """List ingested sources using ``get_source_catalog`` via ``ToolRegistry``."""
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
            from scripts.ingest_all import run_ingest

            await asyncio.to_thread(run_ingest, raw_dir=raw_dir)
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
        else "LOG"
        if lower.endswith((".log", ".json", ".jsonl"))
        else "EMAIL"
        if lower.endswith((".eml", ".mbox"))
        else "SLACK"
        if "slack" in lower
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
