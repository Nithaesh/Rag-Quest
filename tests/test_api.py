"""Lightweight verification for Stage 4 FastAPI backend and SSE streaming."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from apps.api.dependencies import get_qa_graph
from apps.api.main import create_app
from core.agents import create_qa_graph
from core.llm.exceptions import LLMConfigurationError


class _ScriptedChatModel(BaseChatModel):
    """Minimal scripted BaseChatModel for offline Stage 4 API tests."""

    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-api-test-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.calls, len(self.outputs) - 1)
        self.calls += 1
        msg = AIMessage(content=self.outputs[idx])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _build_test_graph() -> Any:
    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "document",
                    "relevant_sources": ["document"],
                    "reasoning": "Document policy question.",
                    "requires_multi_source": False,
                    "entity_hints": ["Northstar Media"],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(
        outputs=[
            "Allocated $140,000 to Northstar Media [DOC: Q3_Marketing_Budget_Draft.pdf#p2]."
        ]
    )
    return create_qa_graph(mode="mock", fast_llm=fast_llm, reasoning_llm=reasoning_llm)


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_obj: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_obj = json.loads(line.split(":", 1)[1].strip())
        frames.append((event_name, data_obj))
    return frames


def test_health_endpoint_reports_ready() -> None:
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["graph_ready"] is True
        assert body["tool_mode"] in ("mock", "real")


def test_chat_validates_blank_question() -> None:
    app = create_app()
    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"question": "   "})
        assert resp.status_code == 422


def test_chat_endpoint_invokes_stage3_graph() -> None:
    app = create_app()
    app.dependency_overrides[get_qa_graph] = _build_test_graph

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"question": "What happened to the Northstar Media budget?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["tools_executed"] == ["search_documents"]
        assert body["citations"] == ["[DOC: Q3_Marketing_Budget_Draft.pdf#p2]"]
        assert len(body["evidence"]) >= 1
        assert body["conversation_id"]


def test_chat_stream_emits_compliant_sse_events() -> None:
    app = create_app()
    app.dependency_overrides[get_qa_graph] = _build_test_graph

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat/stream",
            json={
                "question": "What happened to the Northstar Media budget?",
                "conversation_id": "conv-123",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        frames = _parse_sse_frames(resp.text)
        event_names = [name for name, _ in frames]
        assert event_names[0] == "status"
        assert "node_start" in event_names
        assert "node_complete" in event_names
        assert "tool_start" in event_names
        assert "tool_complete" in event_names
        assert "evidence" in event_names
        assert event_names[-1] == "complete"

        complete_payload = frames[-1][1]
        assert complete_payload["conversation_id"] == "conv-123"
        assert complete_payload["citations"] == ["[DOC: Q3_Marketing_Budget_Draft.pdf#p2]"]


def test_chat_handles_configuration_errors_safely() -> None:
    class _BrokenGraph:
        async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
            raise LLMConfigurationError("Missing GEMINI_API_KEY")

    app = create_app()
    app.dependency_overrides[get_qa_graph] = lambda: _BrokenGraph()

    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"question": "Test question"})
        assert resp.status_code == 503
        assert "GEMINI_API_KEY" in resp.json()["detail"]
