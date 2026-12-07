"""Health, synchronous chat, and SSE streaming endpoints."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from apps.api.dependencies import (
    ApiSettings,
    get_api_settings,
    get_evidence_cache,
    get_persistent_run_store,
    get_qa_graph,
    get_rate_limiter,
    get_tool_registry,
)
from apps.api.schemas.chat import ChatRequest, ChatResponse, HealthResponse
from apps.api.services.streaming import build_chat_response, stream_qa_events
from core.agents.tool_errors import ToolError
from core.agents.tool_registry import ToolRegistry
from core.llm.exceptions import LLMConfigurationError, LLMError

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["health"])
async def health_check(
    request: Request,
    settings: ApiSettings = Depends(get_api_settings),  # noqa: B008
    registry: ToolRegistry = Depends(get_tool_registry),  # noqa: B008
) -> HealthResponse:
    """Return backend health, active tool mode, and Q&A graph readiness."""
    graph_ready = getattr(request.app.state, "qa_graph", None) is not None
    return HealthResponse(
        status="ok",
        service="clarion-api",
        version=settings.api_version,
        tool_mode=registry.mode,
        graph_ready=graph_ready,
    )


@router.post("/api/classify-mode", tags=["chat"])
async def classify_mode_endpoint(payload: ChatRequest) -> dict[str, str]:
    """Automatically classify whether a query fits Ask (fast RAG) or Investigate (deep)."""
    from core.agents.mode_router import classify_query_mode

    mode, reason = classify_query_mode(payload.question)
    return {"mode": mode, "reason": reason}


@router.get("/api/health/readiness", tags=["health"])
async def health_readiness(
    request: Request,
    live: bool = False,
    registry: ToolRegistry = Depends(get_tool_registry),  # noqa: B008
) -> dict[str, Any]:
    """Return detailed preflight readiness status for all stores and LLM providers."""
    from core.agents.preflight import check_llm_health, check_readiness

    report = check_readiness(tool_mode=registry.mode)
    if live:
        llm_ok, degraded, roles, detail = await check_llm_health()
        report = report.model_copy(
            update={
                "llm_ready": llm_ok,
                "degraded": degraded,
                "llm_roles": roles,
                "ready": (report.tool_mode == "real" and report.data_ready and llm_ok),
                "warnings": (
                    [*report.warnings, detail] if (not llm_ok or degraded) else report.warnings
                ),
            }
        )
    request.app.state.readiness = report
    return report.model_dump(mode="json")


@router.post("/api/chat", response_model=ChatResponse, tags=["chat"])
async def chat(
    payload: ChatRequest,
    request: Request,
    qa_graph: Any = Depends(get_qa_graph),  # noqa: B008
    evidence_cache: dict[str, dict[str, Any]] = Depends(get_evidence_cache),  # noqa: B008
    run_store: Any = Depends(get_persistent_run_store),  # noqa: B008
    rate_limiter: Any = Depends(get_rate_limiter),  # noqa: B008
) -> ChatResponse:
    """Execute the Stage 3 LangGraph Q&A workflow and return the structured answer."""
    if rate_limiter is not None:
        rate_limiter.check(request)
    conversation_id = payload.conversation_id or str(uuid4())
    logger.info("Chat request received | conversation_id=%s", conversation_id)

    from core.llm.audit import llm_audit_scope

    try:
        with llm_audit_scope() as tracker:
            graph_state = await qa_graph.ainvoke({"question": payload.question})
            usage_summary = tracker.summarize()
            logger.info(
                "Chat LLM usage | conversation_id=%s calls=%d total_tokens=%d "
                "local_ollama=%s",
                conversation_id,
                usage_summary.get("total_calls", 0),
                usage_summary.get("total_tokens", 0),
                usage_summary.get("used_local_ollama", False),
            )
    except LLMConfigurationError as exc:
        logger.error("LLM configuration error | conversation_id=%s detail=%s", conversation_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM provider is not configured.",
        ) from exc
    except (LLMError, ToolError) as exc:
        logger.error(
            "Upstream execution error | conversation_id=%s error_type=%s",
            conversation_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to execute Q&A workflow.",
        ) from exc
    except Exception as exc:
        logger.error(
            "Unexpected error during chat | conversation_id=%s error_type=%s",
            conversation_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error.",
        ) from exc

    response = build_chat_response(
        conversation_id=conversation_id,
        question=payload.question,
        graph_state=graph_state,
    )
    for ev in response.evidence:
        eid = str(ev.get("evidence_id", ""))
        if eid:
            evidence_cache[eid] = ev
    if run_store is not None:
        try:
            run_store.upsert_run(
                run_id=conversation_id,
                kind="chat",
                question=payload.question,
                depth=1,
                status="completed",
                stage="completed",
                report=response.model_dump(mode="json"),
                sources_touched=list(response.sources_used),
            )
        except Exception as exc:
            logger.warning("Failed to persist chat run %s: %s", conversation_id, exc)
    return response


@router.post("/api/chat/stream", tags=["chat"])
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    qa_graph: Any = Depends(get_qa_graph),  # noqa: B008
    rate_limiter: Any = Depends(get_rate_limiter),  # noqa: B008
) -> StreamingResponse:
    """Stream Stage 3 LangGraph Q&A progress and final response via Server-Sent Events."""
    if rate_limiter is not None:
        rate_limiter.check(request)
    conversation_id = payload.conversation_id or str(uuid4())
    logger.info("SSE chat stream started | conversation_id=%s", conversation_id)

    return StreamingResponse(
        stream_qa_events(
            qa_graph=qa_graph,
            question=payload.question,
            conversation_id=conversation_id,
            request=request,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
