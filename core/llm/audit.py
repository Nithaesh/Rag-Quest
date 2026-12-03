"""LLM call auditing, token accounting, and process-wide provider cooldown tracking."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any

from pydantic import BaseModel

logger = logging.getLogger(__name__)


class LLMCallRecord(BaseModel):
    """Sanitized telemetry record for a single LLM invocation (no prompts or secrets)."""

    provider: str
    model: str
    task: str
    node_name: str = "unknown"
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    cached: bool = False
    local_ollama: bool = False
    success: bool = True
    error_type: str | None = None
    error_detail: str | None = None


class LLMAuditTracker:
    """Collects per-request / per-investigation LLM call records and summarizes usage."""

    def __init__(self) -> None:
        self._calls: list[LLMCallRecord] = []
        self._exhausted_providers: set[str] = set()
        self._lock = Lock()

    def record(self, entry: LLMCallRecord) -> None:
        with self._lock:
            self._calls.append(entry)
        logger.info(
            "LLM call | node=%s provider=%s model=%s task=%s in_tok=%d out_tok=%d "
            "latency_ms=%.1f cached=%s local_ollama=%s success=%s%s",
            entry.node_name,
            entry.provider,
            entry.model,
            entry.task,
            entry.input_tokens,
            entry.output_tokens,
            entry.latency_ms,
            entry.cached,
            entry.local_ollama,
            entry.success,
            f" error={entry.error_type}" if entry.error_type else "",
        )

    def mark_provider_exhausted(self, key: str, reason: str = "") -> None:
        """Remember that a provider/model pair is exhausted for this audit scope."""
        with self._lock:
            self._exhausted_providers.add(key)
        logger.warning(
            "LLM provider marked exhausted for this investigation | key=%s reason=%s",
            key,
            reason or "quota exhausted",
        )

    def is_provider_exhausted(self, key: str) -> bool:
        """Return True when ``key`` was exhausted earlier in this audit scope."""
        with self._lock:
            return key in self._exhausted_providers

    def exhausted_providers(self) -> list[str]:
        """Return the exhausted provider/model keys for this audit scope."""
        with self._lock:
            return sorted(self._exhausted_providers)

    @property
    def calls(self) -> list[LLMCallRecord]:
        with self._lock:
            return list(self._calls)

    def summarize(self) -> dict[str, Any]:
        calls = self.calls
        by_provider: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "calls": 0,
                "successful_calls": 0,
                "failed_calls": 0,
                "cached_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "latency_ms": 0.0,
            }
        )
        by_node: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "calls": 0,
                "providers": [],
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            }
        )

        total_in = 0
        total_out = 0
        total_lat = 0.0
        ok_count = 0
        fail_count = 0
        cache_count = 0
        used_ollama = False

        for c in calls:
            total_in += c.input_tokens
            total_out += c.output_tokens
            total_lat += c.latency_ms
            if c.success:
                ok_count += 1
            else:
                fail_count += 1
            if c.cached:
                cache_count += 1
            if c.local_ollama and c.success:
                used_ollama = True

            p = by_provider[c.provider]
            p["calls"] += 1
            p["successful_calls"] += 1 if c.success else 0
            p["failed_calls"] += 0 if c.success else 1
            p["cached_calls"] += 1 if c.cached else 0
            p["input_tokens"] += c.input_tokens
            p["output_tokens"] += c.output_tokens
            p["total_tokens"] += c.total_tokens
            p["latency_ms"] = round(p["latency_ms"] + c.latency_ms, 2)

            n = by_node[c.node_name]
            n["calls"] += 1
            label = f"{c.provider}:{c.model}"
            if label not in n["providers"]:
                n["providers"].append(label)
            n["input_tokens"] += c.input_tokens
            n["output_tokens"] += c.output_tokens
            n["total_tokens"] += c.total_tokens

        return {
            "total_calls": len(calls),
            "successful_calls": ok_count,
            "failed_calls": fail_count,
            "cached_calls": cache_count,
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_tokens": total_in + total_out,
            "total_latency_ms": round(total_lat, 2),
            "used_local_ollama": used_ollama,
            "exhausted_providers": self.exhausted_providers(),
            "by_provider": dict(by_provider),
            "by_node": dict(by_node),
            "calls": [c.model_dump() for c in calls],
        }


_CURRENT_TRACKER: ContextVar[LLMAuditTracker | None] = ContextVar(
    "ragquest_llm_audit_tracker", default=None
)
_CURRENT_NODE: ContextVar[str] = ContextVar("ragquest_llm_node_name", default="unknown")


def get_current_audit_tracker() -> LLMAuditTracker | None:
    return _CURRENT_TRACKER.get()


def get_current_node_name() -> str:
    return _CURRENT_NODE.get()


def record_llm_call(entry: LLMCallRecord) -> None:
    tracker = _CURRENT_TRACKER.get()
    if tracker is not None:
        tracker.record(entry)


@contextmanager
def llm_audit_scope() -> Iterator[LLMAuditTracker]:
    """Start an isolated LLM audit scope for a single Q&A or Investigation execution."""
    tracker = LLMAuditTracker()
    token = _CURRENT_TRACKER.set(tracker)
    try:
        yield tracker
    finally:
        _CURRENT_TRACKER.reset(token)


@contextmanager
def llm_node_context(node_name: str) -> Iterator[None]:
    """Tag all LLM invocations inside this block with ``node_name``."""
    token = _CURRENT_NODE.set(node_name)
    try:
        yield
    finally:
        _CURRENT_NODE.reset(token)


class ProviderCooldownRegistry:
    """Process-wide circuit-breaker/cooldown store shared across ResilientChatModel instances."""

    def __init__(self) -> None:
        self._until: dict[str, float] = {}
        self._lock = Lock()

    def set_cooldown(self, key: str, seconds: float) -> None:
        if seconds <= 0:
            return
        deadline = time.monotonic() + seconds
        with self._lock:
            existing = self._until.get(key, 0.0)
            if deadline > existing:
                self._until[key] = deadline

    def remaining_cooldown(self, key: str) -> float:
        now = time.monotonic()
        with self._lock:
            until = self._until.get(key, 0.0)
            if until <= now:
                self._until.pop(key, None)
                return 0.0
            return round(until - now, 2)

    def is_cooled_down(self, key: str) -> bool:
        return self.remaining_cooldown(key) > 0.0

    def clear(self) -> None:
        with self._lock:
            self._until.clear()

    def snapshot(self) -> dict[str, float]:
        now = time.monotonic()
        with self._lock:
            active: dict[str, float] = {}
            for key, until in list(self._until.items()):
                rem = until - now
                if rem > 0:
                    active[key] = round(rem, 2)
                else:
                    self._until.pop(key, None)
            return active


_GLOBAL_COOLDOWNS = ProviderCooldownRegistry()


def get_provider_cooldowns() -> ProviderCooldownRegistry:
    """Return the process-wide ``ProviderCooldownRegistry``."""
    return _GLOBAL_COOLDOWNS
