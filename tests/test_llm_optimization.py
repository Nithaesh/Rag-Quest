"""Tests for LLM call audit, provider cooldowns, task routing, and investigation efficiency."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.agents.investigation.config import InvestigationConfig
from core.agents.investigation.graph import ainvoke_investigation
from core.agents.investigation.nodes import _format_evidence_map
from core.agents.investigation.planner import action_signature
from core.llm.audit import get_provider_cooldowns, llm_audit_scope, llm_node_context
from core.llm.cache import LLMResponseCache
from core.llm.config import LLMSettings, load_llm_settings
from core.llm.exceptions import (
    LLMProviderExhaustedError,
    LLMQuotaExhaustedError,
    LLMServiceUnavailableError,
    classify_provider_error,
    extract_retry_after_seconds,
)
from core.llm.factory import ProviderCandidate, ResilientChatModel, get_llm


class _FakeProviderModel(BaseChatModel):
    provider_label: str
    responses: list[Any]
    call_count: int = 0

    @property
    def _llm_type(self) -> str:
        return f"fake-{self.provider_label}"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.call_count, len(self.responses) - 1)
        self.call_count += 1
        item = self.responses[idx]
        if isinstance(item, Exception):
            raise item
        msg = AIMessage(
            content=str(item),
            usage_metadata={"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture(autouse=True)
def _reset_cooldowns() -> None:
    get_provider_cooldowns().clear()
    yield
    get_provider_cooldowns().clear()


def test_task_specific_routing_and_direct_provider_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "LLM_PRIMARY_PROVIDER",
        "LLM_FALLBACK_PROVIDER",
        "LLM_FAST_PROVIDER",
        "LLM_REASONING_PROVIDER",
        "LLM_OLLAMA_ENABLED",
        "OLLAMA_ENABLED",
    ):
        monkeypatch.delenv(var, raising=False)
    settings = LLMSettings(
        _env_file=None,
        gemini_api_key="g-key",
        groq_api_key="q-key",
        llm_ollama_enabled=True,
    )
    assert settings.get_provider_chain(task="fast") == ["ollama", "gemini", "groq"]
    assert settings.get_provider_chain(task="reasoning") == ["gemini", "groq"]
    assert settings.get_provider_chain(primary_override="groq", task="fast") == ["groq"]

    fast_ollama = get_llm("fast", settings=settings)
    assert fast_ollama.provider_chain[0][0] == "ollama"

    direct_groq = get_llm("fast", provider="groq", settings=settings)
    assert direct_groq.provider_chain == [("groq", settings.llm_groq_fast_model)]


def test_provider_cooldown_on_gemini_quota_and_groq_429_and_audit(tmp_path: Path) -> None:
    gemini_fake = _FakeProviderModel(
        provider_label="gemini",
        responses=[RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")],
    )
    groq_fake = _FakeProviderModel(
        provider_label="groq",
        responses=["GROQ_OK_1", "GROQ_OK_2"],
    )
    cache = LLMResponseCache(enabled=True, ttl_seconds=60, directory=tmp_path / "cache")

    model = ResilientChatModel(
        task="reasoning",
        temperature=0.0,
        candidates=[
            ProviderCandidate(
                provider="gemini", model_name="gemini-3.5-flash-lite", model=gemini_fake
            ),
            ProviderCandidate(provider="groq", model_name="openai/gpt-oss-120b", model=groq_fake),
        ],
        max_retries=0,
        response_cache=cache,
        quota_cooldown_seconds=120.0,
    )

    with llm_audit_scope() as tracker:
        with llm_node_context("investigation:analyze_evidence"):
            r1 = model.invoke("Analyze evidence batch A")
        with llm_node_context("investigation:synthesize_report"):
            r2 = model.invoke("Synthesize batch B")
        # Cache hit on identical prompt should not invoke groq_fake again
        with llm_node_context("investigation:synthesize_report"):
            r3 = model.invoke("Synthesize batch B")

    assert r1.content == "GROQ_OK_1"
    assert r2.content == "GROQ_OK_2"
    assert r3.content == "GROQ_OK_2"
    # Gemini was called once, cooled down, then skipped on calls 2 & 3
    assert gemini_fake.call_count == 1
    assert groq_fake.call_count == 2
    assert get_provider_cooldowns().is_cooled_down("gemini:gemini-3.5-flash-lite")

    summary = tracker.summarize()
    assert summary["successful_calls"] == 3
    assert summary["failed_calls"] == 1
    assert summary["cached_calls"] == 1
    assert summary["total_input_tokens"] > 0
    assert summary["used_local_ollama"] is False
    assert "investigation:analyze_evidence" in summary["by_node"]
    assert "groq" in summary["by_provider"]
    cache.close()


def test_groq_429_sets_retry_after_cooldown() -> None:
    groq_429 = _FakeProviderModel(
        provider_label="groq",
        responses=[
            RuntimeError("Error code: 429 - rate_limit_exceeded. Please try again in 9.5s.")
        ],
    )
    model = ResilientChatModel(
        task="reasoning",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="groq", model_name="openai/gpt-oss-120b", model=groq_429),
        ],
        max_retries=0,
        response_cache=None,
    )
    with pytest.raises(LLMProviderExhaustedError):
        model.invoke("test")

    rem = get_provider_cooldowns().remaining_cooldown("groq:openai/gpt-oss-120b")
    assert rem >= 8.0


def test_evidence_compression_and_action_signature_normalization() -> None:
    evidence = {
        f"ev-{i}": {
            "source_type": "doc",
            "source_id": f"file_{i}.pdf",
            "citation": f"[DOC: file_{i}.pdf#p1]",
            "content": "A" * 500,
        }
        for i in range(25)
    }
    formatted = _format_evidence_map(evidence, max_items=18, max_chars_per_item=360)
    assert "[DOC: file_0.pdf#p1]" in formatted
    assert "7 additional evidence item(s) omitted for brevity" in formatted
    assert "A" * 400 not in formatted

    sig1 = action_signature("search_documents", {"query": "  Q3 Marketing   Spend ", "k": 8})
    sig2 = action_signature("search_documents", {"query": "q3 marketing spend", "k": 8})
    assert sig1 == sig2


def test_investigation_records_llm_usage_and_skips_final_gap_call() -> None:
    import json

    fast = _FakeProviderModel(
        provider_label="ollama",
        responses=[
            json.dumps(
                {
                    "objective": "Check Q3 spend",
                    "entities": [],
                    "time_period": "Q3",
                    "departments": ["Marketing"],
                    "metrics": ["spend"],
                    "ambiguities": [],
                }
            ),
            # Grounding extract_claims
            json.dumps({"claims": []}),
        ],
    )
    reasoning = _FakeProviderModel(
        provider_label="gemini",
        responses=[
            # 1. generate_hypotheses
            json.dumps(
                {
                    "hypotheses": [
                        {
                            "hypothesis_id": "H1",
                            "statement": "Marketing spend increased in Q3.",
                            "rationale": "Campaigns ran.",
                        }
                    ]
                }
            ),
            # 2. plan_investigation
            json.dumps(
                {
                    "objective": "Check Q3 spend",
                    "questions_to_answer": ["What was Q3 spend?"],
                    "tool_calls": [
                        {
                            "tool_name": "search_documents",
                            "arguments": {"query": "Q3 marketing", "k": 2},
                            "reason": "Find Q3 docs",
                            "expected_evidence": "Q3 spend",
                            "target_hypothesis_ids": ["H1"],
                        }
                    ],
                }
            ),
            # 3. analyze_evidence
            json.dumps(
                {
                    "findings": [
                        {
                            "finding_id": "F1",
                            "description": "Mock doc found.",
                            "establishes": "Mock doc.",
                            "hypothesis_ids": ["H1"],
                            "supporting_evidence_ids": ["mock-doc-001"],
                            "contradicting_evidence_ids": [],
                            "explanation": "Matches mock-doc-001.",
                        }
                    ],
                    "contradictions": [],
                }
            ),
            # 4. evaluate_hypotheses
            json.dumps(
                {
                    "evaluations": [
                        {
                            "hypothesis_id": "H1",
                            "status": "SUPPORTED",
                            "supporting_evidence_ids": ["mock-doc-001"],
                            "contradicting_evidence_ids": [],
                            "evidence_gaps": [],
                            "explanation": "Supported.",
                        }
                    ]
                }
            ),
            # 5. synthesize_report (note: identify_evidence_gaps was skipped at max_iterations=1!)
            json.dumps(
                {
                    "executive_summary": "Q3 spend documented.",
                    "proposed_conclusion": "Q3 spend documented [mock-doc-001].",
                }
            ),
        ],
    )

    state = asyncio.run(
        ainvoke_investigation(
            "Check Q3 spend",
            mode="mock",
            fast_llm=fast,
            reasoning_llm=reasoning,
            grounding_llm=fast,
            config=InvestigationConfig(max_iterations=1, max_tool_calls=4, max_hypotheses=2),
        )
    )
    report = state["final_report"]
    assert report["iterations_completed"] == 1
    assert "llm_usage" in report
    assert isinstance(report["llm_usage"], dict)


def test_gemini_default_is_flash_lite_and_503_cooldown_falls_back_promptly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "LLM_GEMINI_FAST_MODEL",
        "LLM_GEMINI_REASONING_MODEL",
        "LLM_FAST_MODEL",
        "LLM_REASONING_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    default_settings = LLMSettings(_env_file=None, gemini_api_key="g-key", groq_api_key="q-key")
    assert default_settings.get_model_name("gemini", "fast") == "gemini-3.5-flash-lite"
    assert default_settings.get_model_name("gemini", "reasoning") == "gemini-3.5-flash-lite"

    custom_settings = LLMSettings(
        _env_file=None,
        gemini_api_key="g-key",
        groq_api_key="q-key",
        llm_gemini_reasoning_model="gemini-4-hydrogen",
    )
    # A stale shell export must not route production traffic to a retired model.
    assert custom_settings.get_model_name("gemini", "reasoning") == "gemini-3.5-flash-lite"

    err_503 = RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
    classified = classify_provider_error(err_503)
    assert isinstance(classified, LLMServiceUnavailableError)
    assert not isinstance(classified, LLMQuotaExhaustedError)

    gemini_503 = _FakeProviderModel(provider_label="gemini", responses=[err_503, err_503, err_503])
    groq_ok = _FakeProviderModel(provider_label="groq", responses=["GROQ_1", "GROQ_2"])
    model = ResilientChatModel(
        task="reasoning",
        temperature=0.0,
        candidates=[
            ProviderCandidate(
                provider="gemini", model_name="gemini-3.5-flash-lite", model=gemini_503
            ),
            ProviderCandidate(provider="groq", model_name="openai/gpt-oss-120b", model=groq_ok),
        ],
        max_retries=2,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
        service_unavailable_max_retries=1,
        service_unavailable_cooldown_seconds=60.0,
        response_cache=None,
    )

    assert model.invoke("first").content == "GROQ_1"
    assert gemini_503.call_count == 2  # 1 initial + 1 capped 503 retry
    assert get_provider_cooldowns().is_cooled_down("gemini:gemini-3.5-flash-lite")

    assert model.invoke("second").content == "GROQ_2"
    assert gemini_503.call_count == 2  # skipped during 503 cooldown
    assert groq_ok.call_count == 2


def test_ollama_primary_qwen25_3b_config_and_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setenv("OLLAMA_ENABLED", "true")
    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    monkeypatch.setenv("LLM_OLLAMA_FAST_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("LLM_OLLAMA_REASONING_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "120")

    settings = LLMSettings(_env_file=None)
    assert settings.llm_ollama_enabled is True
    assert settings.llm_fallback_provider is None
    assert settings.ollama_base_url == "http://localhost:11434"
    assert settings.llm_timeout_seconds == 120.0

    fast = get_llm("fast", settings=settings, use_cache=False)
    reasoning = get_llm("reasoning", settings=settings, use_cache=False)
    assert fast.provider_chain == [("ollama", "qwen2.5:3b")]
    assert reasoning.provider_chain == [("ollama", "qwen2.5:3b")]

    failing_ollama = _FakeProviderModel(
        provider_label="ollama",
        responses=[ConnectionError("Connection refused to http://localhost:11434")],
    )
    broken = ResilientChatModel(
        task="fast",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="ollama", model_name="qwen2.5:3b", model=failing_ollama)
        ],
        max_retries=0,
        response_cache=None,
    )
    with pytest.raises(LLMProviderExhaustedError, match="ollama"):
        broken.invoke("hello")


def test_env_overrides_yaml_and_all_gemini_tasks_resolve_flash_lite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config_path = tmp_path / "llm.yaml"
    config_path.write_text(
        """
primary_provider: gemini
fallback_provider: groq
providers:
  gemini:
    fast_model: gemini-4-hydrogen
    reasoning_model: gemini-4-hydrogen
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("LLM_GEMINI_REASONING_MODEL", "gemini-4-hydrogen")

    settings = load_llm_settings(config_path, load_env_file=False)
    assert settings.get_model_name("gemini", "fast") == "gemini-3.5-flash-lite"
    assert settings.get_model_name("gemini", "reasoning") == "gemini-3.5-flash-lite"
    assert {
        settings.get_model_name("gemini", "fast"),
        settings.get_model_name("gemini", "reasoning"),
    } == {"gemini-3.5-flash-lite"}

    # Generic task overrides also cannot smuggle in the retired Gemini alias.
    generic = LLMSettings(
        _env_file=None,
        gemini_api_key="g-key",
        llm_primary_provider="gemini",
        llm_reasoning_model="gemini-4-hydrogen",
    )
    assert generic.get_model_name("gemini", "reasoning") == "gemini-3.5-flash-lite"


def test_retry_after_parsing_handles_groq_durations_and_headers() -> None:
    groq_message = RuntimeError(
        "429 rate_limit_exceeded. Please try again in 7m3.84s."
    )
    assert extract_retry_after_seconds(groq_message) == 423.84

    header_exc = RuntimeError("429 too many requests")
    header_exc.response = SimpleNamespace(  # type: ignore[attr-defined]
        status_code=429,
        headers={"retry-after": "120"},
    )
    assert extract_retry_after_seconds(header_exc) == 120.0

    reset_exc = RuntimeError("429 rate_limit_exceeded")
    reset_exc.response = SimpleNamespace(  # type: ignore[attr-defined]
        status_code=429,
        headers={"x-ratelimit-reset-tokens": "9.5s"},
    )
    assert extract_retry_after_seconds(reset_exc) == 9.5


def test_groq_tpd_daily_quota_is_classified_and_not_retried(
    tmp_path: Path,
) -> None:
    daily = RuntimeError(
        "Error code: 429 - Rate limit reached for model `openai/gpt-oss-120b` "
        "on tokens per day (TPD): Limit 200000, Used 199999. "
        "Please try again in 7m3.84s."
    )
    assert isinstance(classify_provider_error(daily), LLMQuotaExhaustedError)

    primary = _FakeProviderModel(provider_label="gemini", responses=[daily, daily])
    fallback = _FakeProviderModel(provider_label="groq", responses=["fallback-ok"])
    model = ResilientChatModel(
        task="reasoning",
        temperature=0.0,
        candidates=[
            ProviderCandidate(
                provider="gemini", model_name="gemini-3.5-flash-lite", model=primary
            ),
            ProviderCandidate(provider="groq", model_name="openai/gpt-oss-120b", model=fallback),
        ],
        max_retries=2,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
        quota_cooldown_seconds=30.0,
        response_cache=None,
    )

    with llm_audit_scope():
        assert model.invoke("first").content == "fallback-ok"
        assert primary.call_count == 1  # no 1-3s retry loop on daily TPD exhaustion
        assert (
            get_provider_cooldowns().remaining_cooldown(
                "gemini:gemini-3.5-flash-lite"
            )
            >= 423.0
        )
        assert model.invoke("second").content == "fallback-ok"
        assert primary.call_count == 1  # exhausted for the rest of this investigation


def test_cooled_last_candidate_is_skipped_instead_of_called(tmp_path: Path) -> None:
    daily = RuntimeError(
        "Error code: 429 - tokens per day (TPD): Limit 100. Please try again in 2m."
    )
    primary = _FakeProviderModel(provider_label="gemini", responses=[daily, daily])
    model = ResilientChatModel(
        task="reasoning",
        temperature=0.0,
        candidates=[
            ProviderCandidate(
                provider="gemini", model_name="gemini-3.5-flash-lite", model=primary
            )
        ],
        max_retries=1,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
        response_cache=None,
    )

    with pytest.raises(LLMProviderExhaustedError):
        model.invoke("first")
    assert primary.call_count == 1

    with pytest.raises(LLMProviderExhaustedError):
        model.invoke("second")
    assert primary.call_count == 1  # last candidate is not called while cooling down
