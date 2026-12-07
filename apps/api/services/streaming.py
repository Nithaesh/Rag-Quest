"""Server-Sent Events (SSE) streaming adapter for the Stage 3 LangGraph Q&A graph."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request

from apps.api.schemas.chat import ChatResponse

logger = logging.getLogger(__name__)

_QA_NODE_NAMES = {
    "classify_question",
    "route_tools",
    "execute_tools",
    "organize_evidence",
    "synthesize_answer",
    "check_citations",
    "ground_claims",
    "handle_unsupported",
    "handle_insufficient_evidence",
    "finalize",
}


def format_sse_event(
    event: str, data: dict[str, Any], *, event_id: int | str | None = None
) -> str:
    """Format a standards-compliant SSE frame with optional id, event name, and JSON payload."""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {payload}\n\n"


def build_chat_response(
    *,
    conversation_id: str,
    question: str,
    graph_state: dict[str, Any],
) -> ChatResponse:
    """Extract a ``ChatResponse`` from the compiled Stage 3 graph's output state."""
    raw_response = graph_state.get("response")
    if isinstance(raw_response, dict):
        return ChatResponse(
            conversation_id=conversation_id,
            question=str(raw_response.get("question", question)),
            answer=str(raw_response.get("answer", "")),
            query_type=str(raw_response.get("query_type", "general_or_unsupported")),
            citations=list(raw_response.get("citations") or []),
            evidence_ids=list(raw_response.get("evidence_ids") or []),
            evidence=list(raw_response.get("evidence") or []),
            sources_used=list(raw_response.get("sources_used") or []),
            tools_executed=list(raw_response.get("tools_executed") or []),
            status=str(raw_response.get("status", "completed")),
            warnings=list(raw_response.get("warnings") or []),
            errors=list(raw_response.get("errors") or []),
        )

    return ChatResponse(
        conversation_id=conversation_id,
        question=question,
        answer=str(graph_state.get("answer", "")),
        query_type=str(graph_state.get("query_type", "general_or_unsupported")),
        citations=list(graph_state.get("citations") or []),
        evidence=list(graph_state.get("evidence") or []),
        sources_used=list(graph_state.get("sources_used") or []),
        status=str(graph_state.get("status", "completed")),
        warnings=list(graph_state.get("warnings") or []),
        errors=list(graph_state.get("errors") or []),
    )


async def stream_qa_events(
    *,
    qa_graph: Any,
    question: str,
    conversation_id: str,
    request: Request,
) -> AsyncIterator[str]:
    """Stream real LangGraph node/tool/evidence progress as SSE frames."""
    final_state: dict[str, Any] = {}
    stream_iter = qa_graph.astream_events({"question": question}, version="v2")

    yield format_sse_event(
        "status",
        {
            "conversation_id": conversation_id,
            "status": "started",
            "message": "Q&A workflow started.",
        },
    )

    try:
        async for event in stream_iter:
            if await request.is_disconnected():
                logger.info("SSE client disconnected | conversation_id=%s", conversation_id)
                return

            kind = event.get("event")
            name = str(event.get("name", ""))
            data = event.get("data") or {}

            if kind == "on_chain_start" and name in _QA_NODE_NAMES:
                yield format_sse_event(
                    "node_start",
                    {"conversation_id": conversation_id, "node": name},
                )
                if name == "execute_tools":
                    yield format_sse_event(
                        "tool_start",
                        {"conversation_id": conversation_id, "node": name},
                    )
                continue

            if kind == "on_chain_end" and name in _QA_NODE_NAMES:
                output = data.get("output")
                yield format_sse_event(
                    "node_complete",
                    {"conversation_id": conversation_id, "node": name},
                )

                if isinstance(output, dict):
                    final_state.update(output)

                    if name == "execute_tools":
                        for tool_res in output.get("tool_results") or []:
                            yield format_sse_event(
                                "tool_complete",
                                {
                                    "conversation_id": conversation_id,
                                    "tool_name": tool_res.get("tool_name", ""),
                                    "mode": tool_res.get("mode"),
                                    "success": tool_res.get("success", False),
                                    "evidence_count": len(tool_res.get("evidence") or []),
                                },
                            )
                    elif name == "organize_evidence":
                        ev_items = output.get("evidence") or []
                        if ev_items:
                            yield format_sse_event(
                                "evidence",
                                {
                                    "conversation_id": conversation_id,
                                    "count": len(ev_items),
                                    "sources_used": output.get("sources_used") or [],
                                    "evidence": ev_items,
                                },
                            )
                continue

            if kind == "on_chain_end" and name == "LangGraph":
                output = data.get("output")
                if isinstance(output, dict):
                    final_state.update(output)

        response_payload = build_chat_response(
            conversation_id=conversation_id,
            question=question,
            graph_state=final_state,
        )
        yield format_sse_event("complete", response_payload.model_dump(mode="json"))

    except asyncio.CancelledError:
        logger.info("SSE stream cancelled | conversation_id=%s", conversation_id)
        raise
    except Exception as exc:
        logger.error(
            "SSE stream failed | conversation_id=%s error_type=%s",
            conversation_id,
            type(exc).__name__,
        )
        yield format_sse_event(
            "error",
            {
                "conversation_id": conversation_id,
                "error": "Failed to complete Q&A stream.",
                "error_type": type(exc).__name__,
            },
        )
    finally:
        aclose = getattr(stream_iter, "aclose", None)
        if callable(aclose):
            await aclose()
