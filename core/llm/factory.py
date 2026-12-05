"""Provider-independent LLM factory with retries, fallback, and caching."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama
from pydantic import ConfigDict
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    Retrying,
    retry_if_exception,
    wait_exponential_jitter,
)

from core.llm.audit import (
    LLMCallRecord,
    get_current_audit_tracker,
    get_current_node_name,
    get_provider_cooldowns,
    record_llm_call,
)
from core.llm.cache import LLMResponseCache
from core.llm.config import LLMSettings, ProviderName, TaskType, load_llm_settings
from core.llm.exceptions import (
    LLMConfigurationError,
    LLMProviderExhaustedError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMServiceUnavailableError,
    classify_provider_error,
    extract_retry_after_seconds,
    is_retryable_error,
    should_fallback_on_error,
)

logger = logging.getLogger(__name__)


@dataclass
class ProviderCandidate:
    """A concrete configured LangChain chat model in the fallback chain."""

    provider: ProviderName
    model_name: str
    model: BaseChatModel


ProviderBuilder = Callable[[str, LLMSettings, float], BaseChatModel]


def _build_gemini(model_name: str, settings: LLMSettings, temperature: float) -> BaseChatModel:
    kwargs: dict[str, Any] = {
        "model": model_name,
        "google_api_key": settings.get_api_key("gemini"),
        "timeout": settings.llm_timeout_seconds,
        "max_retries": 0,
        "cache": False,
    }
    if "3.5-flash-lite" in model_name:
        kwargs["thinking_level"] = "low"
    else:
        kwargs["temperature"] = temperature
    return ChatGoogleGenerativeAI(**kwargs)


def _build_groq(model_name: str, settings: LLMSettings, temperature: float) -> BaseChatModel:
    return ChatGroq(
        model_name=model_name,
        groq_api_key=settings.get_api_key("groq"),
        temperature=temperature,
        request_timeout=settings.llm_timeout_seconds,
        max_retries=0,
        cache=False,
    )


def _build_ollama(model_name: str, settings: LLMSettings, temperature: float) -> BaseChatModel:
    return ChatOllama(
        model=model_name,
        base_url=settings.ollama_base_url,
        temperature=temperature,
        validate_model_on_init=False,
        cache=False,
        client_kwargs={"timeout": settings.llm_timeout_seconds},
    )


_PROVIDER_BUILDERS: dict[ProviderName, ProviderBuilder] = {
    "gemini": _build_gemini,
    "groq": _build_groq,
    "ollama": _build_ollama,
}


def _redact_secrets(text: str) -> str:
    import re

    redacted = re.sub(r"AIza[0-9A-Za-z_-]{16,}", "[REDACTED_GEMINI_KEY]", text)
    redacted = re.sub(r"gsk_[0-9A-Za-z]{16,}", "[REDACTED_GROQ_KEY]", redacted)
    redacted = re.sub(r"Bearer\s+[0-9A-Za-z._-]{12,}", "Bearer [REDACTED]", redacted)
    return redacted[:300]


def _log_retry_attempt(provider: str, model_name: str) -> Callable[[RetryCallState], None]:
    def _before_sleep(retry_state: RetryCallState) -> None:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        wait_s = retry_state.next_action.sleep if retry_state.next_action else 0.0
        logger.warning(
            "Transient LLM error on provider '%s' (model '%s'); retrying attempt %d in %.2fs: %s",
            provider,
            model_name,
            retry_state.attempt_number + 1,
            wait_s,
            exc,
        )

    return _before_sleep


class ResilientChatModel(BaseChatModel):
    """LangChain-compatible chat model with Tenacity retries, fallback, and DiskCache."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    task: TaskType
    temperature: float
    candidates: list[ProviderCandidate]
    max_retries: int = 2
    retry_min_wait: float = 1.0
    retry_max_wait: float = 8.0
    response_cache: LLMResponseCache | None = None
    bound_tools_args: dict[str, Any] | None = None
    quota_cooldown_seconds: float = 120.0
    service_unavailable_max_retries: int | None = None
    service_unavailable_cooldown_seconds: float = 60.0
    _cooldown_until: dict[str, float] = {}

    @property
    def _llm_type(self) -> str:
        return "resilient-chat-model"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "temperature": self.temperature,
            "providers": [(c.provider, c.model_name) for c in self.candidates],
        }

    @property
    def provider_chain(self) -> list[tuple[ProviderName, str]]:
        """Ordered list of (provider, model_name) pairs configured for this instance."""
        return [(c.provider, c.model_name) for c in self.candidates]

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        """Return a copy of this resilient model with tools bound for Stage 2 agents."""
        return self.model_copy(
            update={
                "bound_tools_args": {
                    "tools": list(tools),
                    "tool_choice": tool_choice,
                    "kwargs": kwargs,
                }
            }
        )

    def _wait_strategy(self) -> Callable[[RetryCallState], float]:
        exp_wait = wait_exponential_jitter(initial=self.retry_min_wait, max=self.retry_max_wait)

        def _compute_wait(retry_state: RetryCallState) -> float:
            exc = retry_state.outcome.exception() if retry_state.outcome else None
            if exc is not None:
                hinted = extract_retry_after_seconds(exc)
                if hinted is not None:
                    # Respect provider guidance instead of hammering a short-window
                    # rate limit. Daily quota errors are not retried at all.
                    return max(self.retry_min_wait, min(hinted + 0.5, 60.0))
            return exp_wait(retry_state)

        return _compute_wait

    def _should_stop(self, retry_state: RetryCallState) -> bool:
        if retry_state.attempt_number >= (1 + self.max_retries):
            return True
        if (
            self.service_unavailable_max_retries is not None
            and retry_state.outcome is not None
        ):
            exc = retry_state.outcome.exception()
            if (
                exc is not None
                and isinstance(classify_provider_error(exc), LLMServiceUnavailableError)
                and retry_state.attempt_number >= (1 + self.service_unavailable_max_retries)
            ):
                return True
        return False

    def _build_retrying(self, candidate: ProviderCandidate) -> Retrying:
        return Retrying(
            reraise=True,
            stop=self._should_stop,
            wait=self._wait_strategy(),
            retry=retry_if_exception(is_retryable_error),
            before_sleep=_log_retry_attempt(candidate.provider, candidate.model_name),
        )

    def _build_async_retrying(self, candidate: ProviderCandidate) -> AsyncRetrying:
        return AsyncRetrying(
            reraise=True,
            stop=self._should_stop,
            wait=self._wait_strategy(),
            retry=retry_if_exception(is_retryable_error),
            before_sleep=_log_retry_attempt(candidate.provider, candidate.model_name),
        )

    def _prepare_cache_context(
        self,
        candidate: ProviderCandidate,
        messages: list[BaseMessage],
        stop: list[str] | None,
        kwargs: dict[str, Any],
    ) -> tuple[bool, str | None]:
        allow_cache = bool(kwargs.get("cache", True))
        if self.response_cache is None or not self.response_cache.is_cacheable_request(
            messages, allow_cache=allow_cache
        ):
            return False, None

        extra_params: dict[str, Any] = {}
        if self.bound_tools_args is not None:
            extra_params["tools_count"] = len(self.bound_tools_args["tools"])
            extra_params["tool_choice"] = self.bound_tools_args.get("tool_choice")
        key = self.response_cache.build_key(
            provider=candidate.provider,
            model=candidate.model_name,
            messages=messages,
            temperature=self.temperature,
            stop=stop,
            extra_params=extra_params or None,
        )
        return True, key

    @staticmethod
    def _to_chat_result(message: AIMessage, provider: str, *, cached: bool = False) -> ChatResult:
        meta = dict(message.response_metadata or {})
        meta.setdefault("ragquest_provider", provider)
        meta["ragquest_cached"] = cached
        enriched = message.model_copy(update={"response_metadata": meta})
        return ChatResult(generations=[ChatGeneration(message=enriched)])

    def _call_candidate(
        self,
        candidate: ProviderCandidate,
        messages: list[BaseMessage],
        stop: list[str] | None,
        run_manager: CallbackManagerForLLMRun | None,
        kwargs: dict[str, Any],
    ) -> ChatResult:
        call_kwargs = {k: v for k, v in kwargs.items() if k != "cache"}
        if self.bound_tools_args is not None:
            bound = candidate.model.bind_tools(
                self.bound_tools_args["tools"],
                tool_choice=self.bound_tools_args.get("tool_choice"),
                **self.bound_tools_args.get("kwargs", {}),
            )
            ai_msg = bound.invoke(messages, stop=stop, **call_kwargs)
            return self._to_chat_result(ai_msg, candidate.provider, cached=False)

        result = candidate.model._generate(
            messages, stop=stop, run_manager=run_manager, **call_kwargs
        )
        if result.generations:
            msg = result.generations[0].message
            if isinstance(msg, AIMessage):
                return self._to_chat_result(msg, candidate.provider, cached=False)
        return result

    async def _acall_candidate(
        self,
        candidate: ProviderCandidate,
        messages: list[BaseMessage],
        stop: list[str] | None,
        run_manager: AsyncCallbackManagerForLLMRun | None,
        kwargs: dict[str, Any],
    ) -> ChatResult:
        call_kwargs = {k: v for k, v in kwargs.items() if k != "cache"}
        if self.bound_tools_args is not None:
            bound = candidate.model.bind_tools(
                self.bound_tools_args["tools"],
                tool_choice=self.bound_tools_args.get("tool_choice"),
                **self.bound_tools_args.get("kwargs", {}),
            )
            ai_msg = await bound.ainvoke(messages, stop=stop, **call_kwargs)
            return self._to_chat_result(ai_msg, candidate.provider, cached=False)

        result = await candidate.model._agenerate(
            messages, stop=stop, run_manager=run_manager, **call_kwargs
        )
        if result.generations:
            msg = result.generations[0].message
            if isinstance(msg, AIMessage):
                return self._to_chat_result(msg, candidate.provider, cached=False)
        return result

    def _get_cached_result(
        self,
        candidate: ProviderCandidate,
        messages: list[BaseMessage],
        stop: list[str] | None,
        kwargs: dict[str, Any],
    ) -> tuple[bool, str | None, ChatResult | None]:
        cacheable, cache_key = self._prepare_cache_context(candidate, messages, stop, kwargs)
        if cacheable and cache_key is not None and self.response_cache is not None:
            cached_msg = self.response_cache.get(cache_key)
            if cached_msg is not None:
                logger.debug(
                    "LLM cache hit for provider '%s' (model '%s').",
                    candidate.provider,
                    candidate.model_name,
                )
                return cacheable, cache_key, self._to_chat_result(
                    cached_msg, candidate.provider, cached=True
                )
        return cacheable, cache_key, None

    def _store_cached_result(
        self, cacheable: bool, cache_key: str | None, result: ChatResult
    ) -> None:
        if (
            cacheable
            and cache_key is not None
            and self.response_cache is not None
            and result.generations
        ):
            msg = result.generations[0].message
            if isinstance(msg, AIMessage):
                self.response_cache.set(cache_key, msg)

    @staticmethod
    def _cooldown_key(candidate: ProviderCandidate) -> str:
        return f"{candidate.provider}:{candidate.model_name}"

    def _is_provider_cooled_down(self, candidate: ProviderCandidate) -> bool:
        key = self._cooldown_key(candidate)
        cooldowns = get_provider_cooldowns()
        if cooldowns.is_cooled_down(key) or cooldowns.is_cooled_down(candidate.provider):
            return True
        tracker = get_current_audit_tracker()
        return tracker is not None and tracker.is_provider_exhausted(key)

    def _cooldown_reason(self, candidate: ProviderCandidate) -> str:
        key = self._cooldown_key(candidate)
        remaining = get_provider_cooldowns().remaining_cooldown(key)
        if remaining <= 0:
            remaining = get_provider_cooldowns().remaining_cooldown(candidate.provider)
        if remaining > 0:
            return f"Provider '{key}' is cooling down for {remaining:.1f}s."
        return f"Provider '{key}' was exhausted earlier in this investigation."

    @staticmethod
    def _extract_token_usage(
        messages: list[BaseMessage], result: ChatResult | None
    ) -> tuple[int, int, int]:
        if result is not None and result.generations:
            msg = result.generations[0].message
            usage = getattr(msg, "usage_metadata", None) or {}
            if isinstance(usage, dict) and (
                usage.get("input_tokens") is not None or usage.get("output_tokens") is not None
            ):
                in_t = int(usage.get("input_tokens") or 0)
                out_t = int(usage.get("output_tokens") or 0)
                tot_t = int(usage.get("total_tokens") or (in_t + out_t))
                return in_t, out_t, tot_t
            resp_meta = getattr(msg, "response_metadata", None) or {}
            token_usage = resp_meta.get("token_usage") or resp_meta.get("usage") or {}
            if isinstance(token_usage, dict) and token_usage:
                in_t = int(token_usage.get("prompt_tokens") or token_usage.get("input_tokens") or 0)
                out_t = int(
                    token_usage.get("completion_tokens") or token_usage.get("output_tokens") or 0
                )
                tot_t = int(token_usage.get("total_tokens") or (in_t + out_t))
                return in_t, out_t, tot_t

        in_chars = sum(len(str(getattr(m, "content", "") or "")) for m in messages)
        out_chars = 0
        if result is not None and result.generations:
            out_chars = len(str(getattr(result.generations[0].message, "content", "") or ""))
        in_est = max(1, in_chars // 4) if in_chars else 0
        out_est = max(1, out_chars // 4) if out_chars else 0
        return in_est, out_est, in_est + out_est

    def _record_audit(
        self,
        candidate: ProviderCandidate,
        messages: list[BaseMessage],
        result: ChatResult | None,
        *,
        started_at: float,
        cached: bool,
        success: bool,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        in_t, out_t, tot_t = self._extract_token_usage(messages, result)
        record_llm_call(
            LLMCallRecord(
                provider=candidate.provider,
                model=candidate.model_name,
                task=self.task,
                node_name=get_current_node_name(),
                input_tokens=in_t,
                output_tokens=out_t,
                total_tokens=tot_t,
                latency_ms=round((time.perf_counter() - started_at) * 1000.0, 2),
                cached=cached,
                local_ollama=candidate.provider == "ollama",
                success=success,
                error_type=error_type,
                error_detail=_redact_secrets(error_detail) if error_detail else None,
            )
        )

    def _handle_candidate_failure(
        self,
        idx: int,
        candidate: ProviderCandidate,
        exc: Exception,
        errors: list[tuple[str, Exception]],
    ) -> None:
        classified = classify_provider_error(exc)
        errors.append((candidate.provider, classified))
        cooldowns = get_provider_cooldowns()
        key = self._cooldown_key(candidate)
        retry_after = extract_retry_after_seconds(exc)
        tracker = get_current_audit_tracker()

        if isinstance(classified, LLMQuotaExhaustedError):
            # Daily quota errors are hard exhaustion, not a transient 1-3s rate
            # limit. Honour provider retry-after where present and remember the
            # model as exhausted for the remainder of this investigation.
            cooldown_seconds = max(self.quota_cooldown_seconds, retry_after or 0.0)
            cooldowns.set_cooldown(key, cooldown_seconds)
            if tracker is not None:
                tracker.mark_provider_exhausted(key, str(classified))
        elif (
            isinstance(classified, LLMServiceUnavailableError)
            and self.service_unavailable_cooldown_seconds > 0
        ):
            cooldowns.set_cooldown(key, self.service_unavailable_cooldown_seconds)
            if tracker is not None:
                tracker.mark_provider_exhausted(key, f"503 unavailable: {classified}")
        elif isinstance(classified, LLMRateLimitError):
            wait_s = retry_after if retry_after is not None else 15.0
            cooldowns.set_cooldown(key, max(wait_s + 0.5, 5.0))
        elif candidate.provider == "ollama":
            cooldowns.set_cooldown(key, 60.0)
        elif "timeout" in str(classified).lower() or "timed out" in str(classified).lower():
            if tracker is not None:
                tracker.mark_provider_exhausted(key, f"timeout: {classified}")

        if not should_fallback_on_error(classified):
            logger.error(
                "Non-fallback error on provider '%s' (model '%s'): %s",
                candidate.provider,
                candidate.model_name,
                classified,
            )
            raise classified from exc

        if idx < len(self.candidates) - 1:
            next_candidate = self.candidates[idx + 1]
            logger.warning(
                "Provider '%s' (model '%s') failed with %s (%s); falling back to '%s' (%s).",
                candidate.provider,
                candidate.model_name,
                type(classified).__name__,
                _redact_secrets(str(classified)),
                next_candidate.provider,
                next_candidate.model_name,
            )

    def close(self) -> None:
        """Close the underlying response cache if initialized."""
        if self.response_cache is not None:
            self.response_cache.close()

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        errors: list[tuple[str, Exception]] = []

        for idx, candidate in enumerate(self.candidates):
            if self._is_provider_cooled_down(candidate):
                reason = self._cooldown_reason(candidate)
                logger.info(
                    "Skipping provider '%s' (model '%s'): %s",
                    candidate.provider,
                    candidate.model_name,
                    reason,
                )
                errors.append((candidate.provider, LLMRateLimitError(reason)))
                continue

            t0 = time.perf_counter()
            cacheable, cache_key, cached = self._get_cached_result(
                candidate, messages, stop, kwargs
            )
            if cached is not None:
                self._record_audit(
                    candidate, messages, cached, started_at=t0, cached=True, success=True
                )
                return cached

            try:
                retrying = self._build_retrying(candidate)
                result = retrying(
                    self._call_candidate,
                    candidate,
                    messages,
                    stop,
                    run_manager,
                    kwargs,
                )
            except Exception as exc:
                self._record_audit(
                    candidate,
                    messages,
                    None,
                    started_at=t0,
                    cached=False,
                    success=False,
                    error_type=type(classify_provider_error(exc)).__name__,
                    error_detail=str(exc),
                )
                self._handle_candidate_failure(idx, candidate, exc, errors)
                continue

            self._record_audit(
                candidate, messages, result, started_at=t0, cached=False, success=True
            )
            self._store_cached_result(cacheable, cache_key, result)
            return result

        raise LLMProviderExhaustedError(errors)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        errors: list[tuple[str, Exception]] = []

        for idx, candidate in enumerate(self.candidates):
            if self._is_provider_cooled_down(candidate):
                reason = self._cooldown_reason(candidate)
                logger.info(
                    "Skipping provider '%s' (model '%s'): %s",
                    candidate.provider,
                    candidate.model_name,
                    reason,
                )
                errors.append((candidate.provider, LLMRateLimitError(reason)))
                continue

            t0 = time.perf_counter()
            cacheable, cache_key, cached = self._get_cached_result(
                candidate, messages, stop, kwargs
            )
            if cached is not None:
                self._record_audit(
                    candidate, messages, cached, started_at=t0, cached=True, success=True
                )
                return cached

            try:
                retrying = self._build_async_retrying(candidate)
                result = await retrying(
                    self._acall_candidate,
                    candidate,
                    messages,
                    stop,
                    run_manager,
                    kwargs,
                )
            except Exception as exc:
                self._record_audit(
                    candidate,
                    messages,
                    None,
                    started_at=t0,
                    cached=False,
                    success=False,
                    error_type=type(classify_provider_error(exc)).__name__,
                    error_detail=str(exc),
                )
                self._handle_candidate_failure(idx, candidate, exc, errors)
                continue

            self._record_audit(
                candidate, messages, result, started_at=t0, cached=False, success=True
            )
            self._store_cached_result(cacheable, cache_key, result)
            return result

        raise LLMProviderExhaustedError(errors)


def _build_provider_candidate(
    provider: ProviderName,
    task: TaskType,
    settings: LLMSettings,
    temperature: float,
    *,
    role: str,
) -> ProviderCandidate:
    if provider not in _PROVIDER_BUILDERS:
        raise LLMConfigurationError(f"Unsupported LLM provider: '{provider}'")

    settings.validate_provider_credentials(provider, role=role)
    model_name = settings.get_model_name(provider, task)
    builder = _PROVIDER_BUILDERS[provider]
    model = builder(model_name, settings, temperature)
    return ProviderCandidate(provider=provider, model_name=model_name, model=model)


def get_llm(
    task: TaskType = "fast",
    *,
    provider: ProviderName | None = None,
    temperature: float | None = None,
    use_cache: bool | None = None,
    settings: LLMSettings | None = None,
) -> ResilientChatModel:
    """Create a configured, LangChain-compatible chat model for the given task.

    Args:
        task: Workload profile, either ``"fast"`` or ``"reasoning"``.
        provider: Optional explicit provider override (disables automatic fallback).
        temperature: Optional sampling temperature override.
        use_cache: Optional override for disk response caching.
        settings: Optional preloaded ``LLMSettings`` instance.
    """
    if task not in ("fast", "reasoning"):
        raise LLMConfigurationError(f"Invalid task '{task}'. Expected 'fast' or 'reasoning'.")

    cfg = settings or load_llm_settings()
    resolved_temp = cfg.llm_temperature if temperature is None else temperature
    provider_chain = cfg.get_provider_chain(primary_override=provider, task=task)

    candidates = [
        _build_provider_candidate(
            prov,
            task,
            cfg,
            resolved_temp,
            role="primary" if idx == 0 else "fallback",
        )
        for idx, prov in enumerate(provider_chain)
    ]

    cache_enabled = cfg.llm_cache_enabled if use_cache is None else use_cache
    response_cache = LLMResponseCache(
        enabled=cache_enabled,
        ttl_seconds=cfg.llm_cache_ttl,
        directory=cfg.llm_cache_dir,
        skip_sensitive=cfg.llm_cache_skip_sensitive,
    )

    logger.info(
        "LLM configured | task=%s chain=%s",
        task,
        [(c.provider, c.model_name) for c in candidates],
    )

    return ResilientChatModel(
        task=task,
        temperature=resolved_temp,
        candidates=candidates,
        max_retries=cfg.llm_max_retries,
        retry_min_wait=cfg.llm_retry_min_wait,
        retry_max_wait=cfg.llm_retry_max_wait,
        response_cache=response_cache,
        quota_cooldown_seconds=cfg.llm_quota_cooldown_seconds,
        service_unavailable_max_retries=cfg.llm_503_max_retries,
        service_unavailable_cooldown_seconds=cfg.llm_503_cooldown_seconds,
    )
