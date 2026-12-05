"""LLM exception hierarchy and provider error classification."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelInvalidRequestError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelTimeoutError,
)


class LLMError(Exception):
    """Base exception for all LLM infrastructure errors."""


class LLMConfigurationError(LLMError):
    """Raised when LLM provider configuration or credentials are missing or invalid."""


class LLMAuthenticationError(LLMError):
    """Raised when a provider rejects credentials or permissions (non-retryable)."""


class LLMRequestError(LLMError):
    """Raised on non-retryable client/request errors (e.g., invalid model or bad input)."""


class LLMToolCallError(LLMRequestError):
    """Raised when a provider fails to emit a required tool/function call."""


class LLMRateLimitError(LLMError):
    """Raised when a provider enforces a rate limit or quota restriction."""


class LLMQuotaExhaustedError(LLMRateLimitError):
    """Raised when a provider's daily/hard quota is exhausted (skip retries, fallback)."""


class LLMTransientError(LLMError):
    """Raised on temporary network, timeout, or upstream 5xx errors."""


class LLMServiceUnavailableError(LLMTransientError):
    """Raised on temporary HTTP 503 / high-demand unavailability (not quota exhaustion)."""


class LLMProviderExhaustedError(LLMError):
    """Raised when all configured providers fail to complete a request."""

    def __init__(self, errors: list[tuple[str, Exception]]) -> None:
        self.errors = errors
        details = "; ".join(
            f"{provider}: {type(err).__name__}: {err}" for provider, err in errors
        )
        super().__init__(f"All configured LLM providers failed ({details})")


def _extract_status_code(exc: BaseException) -> int | None:
    """Best-effort extraction of an HTTP status code from provider exceptions."""
    for attr in ("status_code", "code"):
        value: Any = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return status
    return None


_DURATION_TOKEN_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![A-Za-z])",
    re.IGNORECASE,
)
_RETRY_HINT_RE = re.compile(
    r"(?:try\s+again\s+in|retry[- ]after(?:\s*(?:in|:))?)\s+"
    r"(?P<duration>\d+(?:\.\d+)?\s*[a-zA-Z]*(?:\s*\d+(?:\.\d+)?\s*[a-zA-Z]*)*)",
    re.IGNORECASE,
)


def _parse_duration_text(value: str) -> float | None:
    """Parse provider duration strings such as ``7m3.84s`` or ``9.5s``."""
    matches = list(_DURATION_TOKEN_RE.finditer(value))
    if not matches:
        stripped = value.strip()
        try:
            seconds = float(stripped)
        except ValueError:
            return None
        return seconds if seconds >= 0 else None

    total = 0.0
    for match in matches:
        amount = float(match.group("value"))
        unit = match.group("unit").lower()
        if unit.startswith("h"):
            total += amount * 3600.0
        elif unit.startswith("m"):
            total += amount * 60.0
        else:
            total += amount
    return total


def _header_value(exc: BaseException, name: str) -> str | None:
    """Read a header from an exception or its attached HTTP response."""
    containers: list[Any] = [getattr(exc, "headers", None)]
    response = getattr(exc, "response", None)
    if response is not None:
        containers.append(getattr(response, "headers", None))

    for headers in containers:
        if not headers:
            continue
        try:
            value = headers.get(name)
        except AttributeError:
            continue
        if value:
            return str(value)
    return None


def extract_retry_after_seconds(exc: BaseException) -> float | None:
    """Best-effort extraction of provider ``retry-after`` guidance in seconds.

    Handles numeric attributes, HTTP ``Retry-After`` headers, Groq
    ``x-ratelimit-reset-tokens`` headers, and message hints such as
    ``Please try again in 7m3.84s``.
    """
    attr_value: Any = getattr(exc, "retry_after", None)
    if isinstance(attr_value, (int, float)) and attr_value >= 0:
        return float(attr_value)
    if isinstance(attr_value, str):
        parsed = _parse_duration_text(attr_value)
        if parsed is not None:
            return parsed

    for header_name in (
        "retry-after",
        "x-ratelimit-reset-tokens",
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset",
    ):
        header_value = _header_value(exc, header_name)
        if not header_value:
            continue
        parsed = _parse_duration_text(header_value)
        if parsed is not None:
            return parsed
        try:
            reset_at = parsedate_to_datetime(header_value)
        except (TypeError, ValueError, OverflowError):
            continue
        if reset_at.tzinfo is None:
            reset_at = reset_at.replace(tzinfo=UTC)
        return max(0.0, (reset_at - datetime.now(UTC)).total_seconds())

    message = str(exc)
    hint_match = _RETRY_HINT_RE.search(message)
    if hint_match:
        parsed = _parse_duration_text(hint_match.group("duration"))
        if parsed is not None:
            return parsed
    return None


def _is_daily_quota_message(upper_msg: str) -> bool:
    return any(
        marker in upper_msg
        for marker in (
            "PERDAY",
            "PER_DAY",
            "PER DAY",
            "REQUESTS_PER_DAY",
            "TOKENS_PER_DAY",
            "TOKENS PER DAY",
            "GENERATEREQUESTSPERDAY",
            "DAILY QUOTA",
            "DAILY LIMIT",
            "DAILY RATE LIMIT",
            "DAILY TOKEN",
            "QUOTA EXCEEDED",
            "LIMIT: 0",
            "(TPD)",
            " TPD",
            "(RPD)",
            " RPD",
        )
    )


def _is_tool_call_failure_message(upper_msg: str) -> bool:
    return any(
        marker in upper_msg
        for marker in (
            "TOOL_USE_FAILED",
            "TOOL CHOICE IS REQUIRED",
            "DID NOT CALL A TOOL",
            "TOOL CALL VALIDATION FAILED",
        )
    )


def classify_provider_error(exc: BaseException) -> LLMError:
    """Map raw provider/SDK exceptions into a uniform, actionable LLMError.

    Non-retryable configuration, authentication, and bad-request errors are
    distinguished from retryable rate-limit and transient failures.
    """
    if isinstance(exc, LLMError):
        return exc

    message = str(exc)
    upper_msg = message.upper()

    if _is_tool_call_failure_message(upper_msg):
        return LLMToolCallError(message)

    # Standardized LangChain Core model exceptions
    if isinstance(exc, (ModelAuthenticationError, ModelPermissionDeniedError)):
        return LLMAuthenticationError(message)
    if isinstance(exc, ModelRateLimitError):
        if _is_daily_quota_message(upper_msg):
            return LLMQuotaExhaustedError(message)
        return LLMRateLimitError(message)
    if isinstance(exc, (ModelConnectionError, ModelTimeoutError)):
        return LLMTransientError(message)
    if isinstance(exc, (ModelInvalidRequestError, ModelNotFoundError)):
        return LLMRequestError(message)
    if isinstance(exc, ModelAPIError):
        status = _extract_status_code(exc)
        if status == 429:
            if _is_daily_quota_message(upper_msg):
                return LLMQuotaExhaustedError(message)
            return LLMRateLimitError(message)
        if status == 503 or "503" in upper_msg or "UNAVAILABLE" in upper_msg:
            return LLMServiceUnavailableError(message)
        if status is not None and status >= 500:
            return LLMTransientError(message)
        if status in (401, 403):
            return LLMAuthenticationError(message)
        if status in (400, 404, 422):
            return LLMRequestError(message)

    # Built-in / httpx transport errors
    if isinstance(
        exc,
        (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.TransportError),
    ):
        return LLMTransientError(message)

    cls_name = type(exc).__name__
    module_name = type(exc).__module__
    status = _extract_status_code(exc)

    if cls_name in ("AuthenticationError", "PermissionDeniedError") or status in (401, 403):
        return LLMAuthenticationError(message)

    if (
        cls_name == "RateLimitError"
        or status == 429
        or "429" in upper_msg
        or "RESOURCE_EXHAUSTED" in upper_msg
        or "RATE_LIMIT_EXCEEDED" in upper_msg
        or "RATE LIMIT REACHED" in upper_msg
    ):
        if _is_daily_quota_message(upper_msg):
            return LLMQuotaExhaustedError(message)
        return LLMRateLimitError(message)

    if cls_name in ("BadRequestError", "NotFoundError", "UnprocessableEntityError") or status in (
        400,
        404,
        422,
    ):
        return LLMRequestError(message)

    if (
        status == 503
        or cls_name in ("ServiceUnavailable", "ServiceUnavailableError")
        or ("503" in upper_msg and "UNAVAILABLE" in upper_msg)
        or "EXPERIENCING HIGH DEMAND" in upper_msg
    ):
        return LLMServiceUnavailableError(message)

    if (
        cls_name in ("APITimeoutError", "APIConnectionError", "InternalServerError", "ServerError")
        or (module_name.startswith("ollama") and cls_name == "RequestError")
        or (status is not None and status >= 500)
    ):
        return LLMTransientError(message)

    if module_name.startswith("ollama") and cls_name == "ResponseError":
        if status == 503 or "503" in upper_msg or "UNAVAILABLE" in upper_msg:
            return LLMServiceUnavailableError(message)
        if status is not None and status >= 500:
            return LLMTransientError(message)
        return LLMRequestError(message)

    if any(
        token in upper_msg
        for token in ("API_KEY_INVALID", "INVALID API KEY", "UNAUTHORIZED", "PERMISSION_DENIED")
    ):
        return LLMAuthenticationError(message)

    return LLMTransientError(message)


def is_retryable_error(exc: BaseException) -> bool:
    """Return True if the error is transient or a short-window rate limit worth retrying.

    Daily/hard quota exhaustion (``LLMQuotaExhaustedError``) and tool-call
    failures (``LLMToolCallError``) are NOT retried on the same provider.
    """
    classified = classify_provider_error(exc)
    if isinstance(classified, (LLMQuotaExhaustedError, LLMToolCallError, LLMServiceUnavailableError)):
        return False
    msg = str(classified).lower()
    if "timeout" in msg or "timed out" in msg:
        return False
    return isinstance(classified, (LLMTransientError, LLMRateLimitError))


def should_fallback_on_error(exc: BaseException) -> bool:
    """Return True if another provider should be attempted after this error."""
    classified = classify_provider_error(exc)
    return isinstance(
        classified,
        (LLMTransientError, LLMRateLimitError, LLMQuotaExhaustedError, LLMToolCallError),
    )
