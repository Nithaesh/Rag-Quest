"""Shared pytest fixtures for test isolation."""

from __future__ import annotations

import pytest

from core.llm.audit import get_provider_cooldowns


@pytest.fixture(autouse=True)
def _reset_global_provider_cooldowns() -> None:
    """Ensure process-wide provider cooldowns do not leak across unit tests."""
    get_provider_cooldowns().clear()
    yield
    get_provider_cooldowns().clear()
