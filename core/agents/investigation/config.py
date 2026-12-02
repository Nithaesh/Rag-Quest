"""Configuration and safety budgets for Stage 6 autonomous investigation agent."""

from __future__ import annotations

import os

from pydantic import BaseModel, Field


class InvestigationConfig(BaseModel):
    """Configurable iteration, tool-call, and retention budgets."""

    max_iterations: int = Field(default=3, ge=1, le=10)
    max_tool_calls: int = Field(default=12, ge=1, le=50)
    max_hypotheses: int = Field(default=5, ge=1, le=10)
    max_evidence_items: int = Field(default=40, ge=1, le=200)
    max_tools_per_iteration: int = Field(default=4, ge=1, le=10)


def load_investigation_config() -> InvestigationConfig:
    """Load ``InvestigationConfig`` from optional environment overrides."""
    def _int_env(name: str, default: int) -> int:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    return InvestigationConfig(
        max_iterations=_int_env("INVESTIGATION_MAX_ITERATIONS", 3),
        max_tool_calls=_int_env("INVESTIGATION_MAX_TOOL_CALLS", 12),
        max_hypotheses=_int_env("INVESTIGATION_MAX_HYPOTHESES", 5),
        max_evidence_items=_int_env("INVESTIGATION_MAX_EVIDENCE_ITEMS", 40),
        max_tools_per_iteration=_int_env("INVESTIGATION_MAX_TOOLS_PER_ITERATION", 4),
    )
