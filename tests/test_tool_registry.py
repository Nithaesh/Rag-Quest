"""Lightweight verification for Stage 2 central tool registry and mock/real modes."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.agents import (
    DuplicateToolError,
    Evidence,
    InvalidToolResultError,
    MissingToolImplementationError,
    SearchDocumentsInput,
    ToolExecutionError,
    ToolInputValidationError,
    ToolModeError,
    ToolRegistry,
    ToolResult,
    UnknownToolError,
    create_default_registry,
)

ALL_EXPECTED_TOOLS = [
    "search_documents",
    "search_comms",
    "get_source_catalog",
    "query_sql",
    "run_validated_sql",
    "search_logs",
    "resolve_entity",
    "build_timeline",
    "get_schema_cards",
    "verify_claims",
]


def test_default_registry_discovers_all_expected_tools() -> None:
    registry = create_default_registry(mode="mock", load_env=False)
    names = [tool.name for tool in registry.list_tools()]
    assert names == ALL_EXPECTED_TOOLS
    assert registry.has_tool("search_documents")
    assert not registry.has_tool("nonexistent_tool")

    summaries = registry.describe_tools()
    assert len(summaries) == 10
    assert all("input_schema" in item for item in summaries)


def test_all_mock_tools_return_valid_tool_results_and_evidence() -> None:
    registry = create_default_registry(mode="mock", load_env=False)

    sample_args: dict[str, dict[str, Any]] = {
        "search_documents": {"query": "marketing campaign budget"},
        "search_comms": {"query": "Northstar Media"},
        "get_source_catalog": {},
        "query_sql": {"question": "Top vendors by spend"},
        "run_validated_sql": {"sql": "SELECT * FROM invoices LIMIT 5"},
        "search_logs": {"query": "PO-4419"},
        "resolve_entity": {"name_or_id": "Northstar Media"},
        "build_timeline": {"entity_ids": ["ENT-MOCK-001"]},
        "get_schema_cards": {},
        "verify_claims": {"claims": ["Invoice exceeded $50k"], "store": {}},
    }

    for tool_name, args in sample_args.items():
        result = registry.execute(tool_name, args)
        assert isinstance(result, ToolResult)
        assert result.success is True
        assert result.tool_name == tool_name
        assert result.mode == "mock"
        assert result.metadata["simulated"] is True

    doc_result = registry.execute("search_documents", {"query": "marketing campaign budget"})
    assert len(doc_result.evidence) >= 1
    assert isinstance(doc_result.evidence[0], Evidence)


def test_unknown_tool_and_input_validation_errors() -> None:
    registry = create_default_registry(mode="mock", load_env=False)

    with pytest.raises(UnknownToolError):
        registry.execute("does_not_exist", {})

    with pytest.raises(ToolInputValidationError):
        registry.execute("search_documents", {"query": ""})

    with pytest.raises(ToolInputValidationError):
        registry.execute("search_documents", {"query": "budget", "unexpected_field": 123})


def test_real_mode_never_falls_back_to_mocks() -> None:
    registry = create_default_registry(mode="real", load_env=False)

    with pytest.raises(MissingToolImplementationError):
        registry.execute("search_documents", {"query": "budget"})


def test_register_real_implementation_and_duplicate_protection() -> None:
    registry = create_default_registry(mode="mock", load_env=False)

    def dev_a_search_documents(
        query: str, k: int = 8, filters: dict[str, Any] | None = None
    ) -> ToolResult:
        return ToolResult(
            success=True,
            data={"query": query, "k": k, "filters": filters},
            evidence=[
                Evidence(
                    evidence_id="real-001",
                    source_type="document",
                    source_id="real_report.pdf",
                    content=f"Real result for {query}",
                    citation="[DOC: real_report.pdf#p1]",
                )
            ],
        )

    registry.register(
        name="search_documents",
        function=dev_a_search_documents,
        input_schema=SearchDocumentsInput,
    )

    with pytest.raises(DuplicateToolError):
        registry.register(
            name="search_documents",
            function=dev_a_search_documents,
            input_schema=SearchDocumentsInput,
        )

    # Mock mode still uses mock
    mock_res = registry.execute("search_documents", {"query": "audit"})
    assert mock_res.mode == "mock"
    assert mock_res.evidence[0].evidence_id.startswith("mock-")

    # Switch to real mode -> uses Developer A's function
    registry.set_mode("real")
    real_res = registry.execute("search_documents", {"query": "audit", "k": 3})
    assert real_res.mode == "real"
    assert real_res.evidence[0].evidence_id == "real-001"
    assert real_res.metadata["simulated"] is False


def test_async_execution_supports_sync_and_async_tools() -> None:
    registry = create_default_registry(mode="mock", load_env=False)

    async def async_sql(question: str, max_rows: int = 200) -> ToolResult:
        await asyncio.sleep(0.001)
        return ToolResult(
            success=True,
            data={"question": question, "max_rows": max_rows, "rows": [{"ok": True}]},
        )

    registry.register_real("query_sql", async_sql)

    async def _run() -> tuple[ToolResult, ToolResult]:
        # Sync mock runs via asyncio.to_thread without blocking
        sync_mock_res = await registry.aexecute("search_documents", {"query": "budget"})
        registry.set_mode("real")
        async_real_res = await registry.aexecute("query_sql", {"question": "Count invoices"})
        return sync_mock_res, async_real_res

    mock_res, real_res = asyncio.run(_run())
    assert mock_res.mode == "mock"
    assert real_res.mode == "real"
    assert real_res.data["rows"] == [{"ok": True}]


def test_invalid_mode_invalid_result_and_execution_failure() -> None:
    with pytest.raises(ToolModeError):
        ToolRegistry(mode="staging", load_env=False)

    registry = create_default_registry(mode="real", load_env=False)
    registry.register_real("get_source_catalog", lambda: "not-a-tool-result")
    with pytest.raises(InvalidToolResultError):
        registry.execute("get_source_catalog", {})

    def failing_tool() -> ToolResult:
        raise RuntimeError("boom")

    registry.register_real("get_schema_cards", failing_tool)
    with pytest.raises(ToolExecutionError, match="boom"):
        registry.execute("get_schema_cards", {})
