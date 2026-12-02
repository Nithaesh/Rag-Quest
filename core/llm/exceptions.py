"""LLM exception hierarchy and provider error classification."""

from __future__ import annotations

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


class LLMRateLimitError(LLMError):
    """Raised when a provider enforces a rate limit or quota restriction."""


class LLMTransientError(LLMError):
    """Raised on temporary network, timeout, or upstream 5xx errors."""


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


def classify_provider_error(exc: BaseException) -> LLMError:
    """Map raw provider/SDK exceptions into a uniform, actionable LLMError.

    Non-retryable configuration, authentication, and bad-request errors are
    distinguished from retryable rate-limit and transient failures.
    """
    if isinstance(exc, LLMError):
        return exc

    # Standardized LangChain Core model exceptions
    if isinstance(exc, (ModelAuthenticationError, ModelPermissionDeniedError)):
        return LLMAuthenticationError(str(exc))
    if isinstance(exc, ModelRateLimitError):
        return LLMRateLimitError(str(exc))
    if isinstance(exc, (ModelConnectionError, ModelTimeoutError)):
        return LLMTransientError(str(exc))
    if isinstance(exc, (ModelInvalidRequestError, ModelNotFoundError)):
        return LLMRequestError(str(exc))
    if isinstance(exc, ModelAPIError):
        status = _extract_status_code(exc)
        if status == 429:
            return LLMRateLimitError(str(exc))
        if status is not None and status >= 500:
            return LLMTransientError(str(exc))
        if status in (401, 403):
            return LLMAuthenticationError(str(exc))
        if status in (400, 404, 422):
            return LLMRequestError(str(exc))

    # Built-in / httpx transport errors
    if isinstance(
        exc,
        (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.TransportError),
    ):
        return LLMTransientError(str(exc))

    # Inspect SDK-specific classes lazily to avoid tight coupling
    cls_name = type(exc).__name__
    module_name = type(exc).__module__
    status = _extract_status_code(exc)
    message = str(exc)
    upper_msg = message.upper()

    if cls_name in ("AuthenticationError", "PermissionDeniedError") or status in (401, 403):
        return LLMAuthenticationError(message)

    if cls_name == "RateLimitError" or status == 429 or "RESOURCE_EXHAUSTED" in upper_msg:
        return LLMRateLimitError(message)

    if cls_name in ("BadRequestError", "NotFoundError", "UnprocessableEntityError") or status in (
        400,
        404,
        422,
    ):
        return LLMRequestError(message)

    if (
        cls_name in ("APITimeoutError", "APIConnectionError", "InternalServerError", "ServerError")
        or (module_name.startswith("ollama") and cls_name == "RequestError")
        or (status is not None and status >= 500)
    ):
        return LLMTransientError(message)

    # Ollama ResponseError: 404 (model missing) is non-retryable; 5xx is transient
    if module_name.startswith("ollama") and cls_name == "ResponseError":
        if status is not None and status >= 500:
            return LLMTransientError(message)
        return LLMRequestError(message)

    # Check common auth strings if SDK wrapped status inconsistently
    if any(
        token in upper_msg
        for token in ("API_KEY_INVALID", "INVALID API KEY", "UNAUTHORIZED", "PERMISSION_DENIED")
    ):
        return LLMAuthenticationError(message)

    return LLMTransientError(message)


def is_retryable_error(exc: BaseException) -> bool:
    """Return True if the error is transient or a rate limit worth retrying."""
    classified = classify_provider_error(exc)
    return isinstance(classified, (LLMTransientError, LLMRateLimitError))


def should_fallback_on_error(exc: BaseException) -> bool:
    """Return True if another provider should be attempted after this error.

    Configuration, authentication, and bad-request errors are not masked by
    silently switching providers.
    """
    classified = classify_provider_error(exc)
    return isinstance(classified, (LLMTransientError, LLMRateLimitError))
