"""Pytest wrapper for the RagQuest real-mode benchmark suite."""

from __future__ import annotations

import pytest

from core.agents.preflight import check_readiness
from tests.benchmark.runner import run_benchmark

_READINESS = check_readiness(tool_mode="real", load_env=True)


@pytest.mark.benchmark
@pytest.mark.skipif(
    not (_READINESS.data_ready and _READINESS.llm_ready),
    reason=f"Real dataset stores or LLM not ready: missing={_READINESS.missing}",
)
def test_benchmark_suite() -> None:
    summary = run_benchmark()
    assert summary["results"], "Benchmark produced no results."
    for r in summary["results"]:
        assert r["accuracy_score"] >= 0.90, f"{r['id']} accuracy below 0.90: {r}"
