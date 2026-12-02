"""Disk-backed LLM response caching with sensitive-content protection."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from diskcache import Cache
from langchain_core.messages import AIMessage, BaseMessage, messages_to_dict

logger = logging.getLogger(__name__)

_CACHE_PAYLOAD_VERSION = 1

# Heuristic patterns for secrets and sensitive tokens that should not be persisted to disk.
_SENSITIVE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"\bgsk_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"(?i)\bbearer\s+[0-9A-Za-z\-_.=]{16,}"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|passwd|access[_-]?token)\s*[:=]\s*\S+"
    ),
)


def contains_sensitive_content(text: str) -> bool:
    """Return True if text matches common credential or secret patterns."""
    return any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)


def _messages_contain_sensitive(messages: list[BaseMessage]) -> bool:
    for msg in messages:
        content = msg.content
        if isinstance(content, str) and contains_sensitive_content(content):
            return True
        if isinstance(content, list):
            for part in content:
                if contains_sensitive_content(json.dumps(part, default=str)):
                    return True
    return False


class LLMResponseCache:
    """Lightweight DiskCache wrapper keyed by provider, model, messages, and settings."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        ttl_seconds: int = 3600,
        directory: str | Path = ".llm_cache",
        skip_sensitive: bool = True,
    ) -> None:
        self.enabled = enabled
        self.ttl_seconds = ttl_seconds
        self.directory = Path(directory)
        self.skip_sensitive = skip_sensitive
        self._cache: Cache | None = None
        if self.enabled:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._cache = Cache(str(self.directory))

    def build_key(
        self,
        *,
        provider: str,
        model: str,
        messages: list[BaseMessage],
        temperature: float,
        stop: list[str] | None = None,
        extra_params: dict[str, Any] | None = None,
    ) -> str:
        """Create a deterministic SHA-256 cache key for an LLM request."""
        canonical_payload = {
            "version": _CACHE_PAYLOAD_VERSION,
            "provider": provider,
            "model": model,
            "temperature": temperature,
            "stop": stop,
            "extra_params": extra_params or {},
            "messages": messages_to_dict(messages),
        }
        serialized = json.dumps(canonical_payload, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        return f"llm:{provider}:{model}:{digest}"

    def is_cacheable_request(
        self,
        messages: list[BaseMessage],
        *,
        allow_cache: bool = True,
    ) -> bool:
        """Check whether caching is enabled and the input is safe to cache."""
        if not self.enabled or not allow_cache or self._cache is None:
            return False
        if self.skip_sensitive and _messages_contain_sensitive(messages):
            logger.debug("Skipping LLM cache lookup/store due to sensitive input markers.")
            return False
        return True

    def get(self, key: str) -> AIMessage | None:
        """Retrieve a cached AIMessage if present and valid."""
        if not self.enabled or self._cache is None:
            return None
        try:
            payload = self._cache.get(key)
        except Exception as exc:
            logger.warning("LLM cache read failed (%s); continuing without cache.", exc)
            return None

        if not isinstance(payload, dict) or payload.get("version") != _CACHE_PAYLOAD_VERSION:
            return None

        raw_msg = payload.get("message")
        if not isinstance(raw_msg, dict):
            return None

        try:
            return AIMessage.model_validate(raw_msg)
        except Exception as exc:
            logger.warning("Failed to deserialize cached AIMessage (%s); ignoring entry.", exc)
            return None

    def set(self, key: str, message: AIMessage) -> None:
        """Store a successful AIMessage response unless it contains sensitive content."""
        if not self.enabled or self._cache is None:
            return

        if self.skip_sensitive:
            text = (
                message.content
                if isinstance(message.content, str)
                else json.dumps(message.content, default=str)
            )
            if contains_sensitive_content(text):
                logger.debug("Skipping LLM cache write due to sensitive output markers.")
                return

        payload = {
            "version": _CACHE_PAYLOAD_VERSION,
            "message": message.model_dump(mode="json"),
        }
        try:
            self._cache.set(key, payload, expire=self.ttl_seconds)
        except Exception as exc:
            logger.warning("LLM cache write failed (%s); continuing without caching.", exc)

    def close(self) -> None:
        """Close the underlying DiskCache connection cleanly."""
        if self._cache is not None:
            self._cache.close()
            self._cache = None
