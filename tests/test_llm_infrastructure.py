"""Lightweight unit checks for Stage 1 LLM infrastructure (no live API calls)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.llm.cache import LLMResponseCache
from core.llm.config import LLMSettings, load_llm_settings
from core.llm.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMProviderExhaustedError,
    LLMTransientError,
)
from core.llm.factory import ProviderCandidate, ResilientChatModel, get_llm


class _FakeChatModel(BaseChatModel):
    """Minimal deterministic BaseChatModel for offline verification."""

    responses: list[Any]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-chat-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        item = self.responses[idx]
        if isinstance(item, Exception):
            raise item
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=str(item)))])


def test_missing_primary_credentials_raise_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    settings = load_llm_settings(load_env_file=False)

    with pytest.raises(LLMConfigurationError, match="GEMINI_API_KEY"):
        get_llm(task="fast", settings=settings)


def test_factory_constructs_configured_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))

    settings = load_llm_settings(load_env_file=False)
    fast = get_llm(task="fast", settings=settings)
    reasoning = get_llm(task="reasoning", settings=settings)

    try:
        assert isinstance(fast, BaseChatModel)
        assert fast.provider_chain == [
            ("gemini", "gemini-3.5-flash-lite"),
            ("groq", "openai/gpt-oss-20b"),
        ]
        assert reasoning.provider_chain == [
            ("gemini", "gemini-4-hydrogen"),
            ("groq", "openai/gpt-oss-120b"),
        ]
    finally:
        fast.close()
        reasoning.close()


def test_retry_then_fallback_and_cache_reuse(tmp_path: Path) -> None:
    primary = _FakeChatModel(
        responses=[
            TimeoutError("first timeout"),
            TimeoutError("second timeout"),
            TimeoutError("still down"),
        ]
    )
    fallback = _FakeChatModel(responses=["fallback response"])
    cache = LLMResponseCache(enabled=True, ttl_seconds=60, directory=tmp_path / "llm_cache")

    model = ResilientChatModel(
        task="fast",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="gemini", model_name="gemini-2.5-flash", model=primary),
            ProviderCandidate(provider="groq", model_name="llama-3.1-8b-instant", model=fallback),
        ],
        max_retries=2,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
        response_cache=cache,
    )

    try:
        res1 = model.invoke("Explain RAG.")
        assert res1.content == "fallback response"
        assert res1.response_metadata["ragquest_provider"] == "groq"
        assert res1.response_metadata["ragquest_cached"] is False
        assert primary.calls == 3  # 1 initial + 2 retries
        assert fallback.calls == 1

        # Second identical call hits the fallback provider cache without re-invoking it
        res2 = model.invoke("Explain RAG.")
        assert res2.content == "fallback response"
        assert res2.response_metadata["ragquest_cached"] is True
        assert fallback.calls == 1
    finally:
        model.close()


def test_authentication_error_fails_without_retry_or_fallback(tmp_path: Path) -> None:
    primary = _FakeChatModel(responses=[LLMAuthenticationError("invalid key")])
    fallback = _FakeChatModel(responses=["should not be called"])
    cache = LLMResponseCache(enabled=False, directory=tmp_path / "unused")

    model = ResilientChatModel(
        task="fast",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="gemini", model_name="gemini-2.5-flash", model=primary),
            ProviderCandidate(provider="groq", model_name="llama-3.1-8b-instant", model=fallback),
        ],
        max_retries=2,
        retry_min_wait=0.0,
        retry_max_wait=0.0,
        response_cache=cache,
    )

    with pytest.raises(LLMAuthenticationError):
        model.invoke("hello")

    assert primary.calls == 1
    assert fallback.calls == 0


def test_sensitive_input_is_not_cached(tmp_path: Path) -> None:
    primary = _FakeChatModel(responses=["first", "second"])
    cache = LLMResponseCache(
        enabled=True, ttl_seconds=60, directory=tmp_path / "cache", skip_sensitive=True
    )
    model = ResilientChatModel(
        task="fast",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="gemini", model_name="gemini-2.5-flash", model=primary),
        ],
        max_retries=0,
        response_cache=cache,
    )

    try:
        r1 = model.invoke("Use api_key=super_secret_value_123")
        r2 = model.invoke("Use api_key=super_secret_value_123")
        assert r1.content == "first"
        assert r2.content == "second"
        assert primary.calls == 2
    finally:
        model.close()


def test_all_providers_exhausted_raises_combined_error(tmp_path: Path) -> None:
    primary = _FakeChatModel(responses=[LLMTransientError("primary down")])
    fallback = _FakeChatModel(responses=[TimeoutError("fallback timeout")])
    cache = LLMResponseCache(enabled=False, directory=tmp_path / "unused")

    model = ResilientChatModel(
        task="fast",
        temperature=0.0,
        candidates=[
            ProviderCandidate(provider="gemini", model_name="gemini-2.5-flash", model=primary),
            ProviderCandidate(provider="groq", model_name="llama-3.1-8b-instant", model=fallback),
        ],
        max_retries=0,
        response_cache=cache,
    )

    with pytest.raises(LLMProviderExhaustedError, match="gemini.*groq"):
        model.invoke("test")


def test_settings_validation_rejects_invalid_retry_bounds() -> None:
    with pytest.raises(ValueError, match="llm_retry_max_wait"):
        LLMSettings(_env_file=None, llm_retry_min_wait=10.0, llm_retry_max_wait=2.0)
