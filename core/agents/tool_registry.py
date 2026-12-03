"""Central tool registry with mock/real switching, validation, and async support."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from collections.abc import Callable
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from core.agents.mocks.mock_tools import (
    mock_build_timeline,
    mock_get_schema_cards,
    mock_get_source_catalog,
    mock_query_sql,
    mock_resolve_entity,
    mock_run_validated_sql,
    mock_search_comms,
    mock_search_documents,
    mock_search_logs,
    mock_verify_claims,
)
from core.agents.tool_errors import (
    DuplicateToolError,
    InvalidToolResultError,
    MissingToolImplementationError,
    ToolExecutionError,
    ToolInputValidationError,
    ToolModeError,
    UnknownToolError,
)
from core.agents.tool_models import (
    BuildTimelineInput,
    Evidence,
    GetSchemaCardsInput,
    GetSourceCatalogInput,
    QuerySqlInput,
    ResolveEntityInput,
    RunValidatedSqlInput,
    SearchCommsInput,
    SearchDocumentsInput,
    SearchLogsInput,
    ToolDefinition,
    ToolMode,
    ToolOwner,
    ToolResult,
    VerifyClaimsInput,
    assert_citation_format,
    repair_citation,
)

logger = logging.getLogger(__name__)


def resolve_tool_mode(mode: ToolMode | str | None = None, *, load_env: bool = True) -> ToolMode:
    """Resolve and validate the tool execution mode (``mock`` or ``real``)."""
    if load_env:
        load_dotenv(override=False)

    raw_mode = mode if mode is not None else os.getenv("TOOL_MODE", "real")
    normalized = str(raw_mode).strip().lower()
    if normalized not in ("mock", "real"):
        raise ToolModeError(
            f"Invalid TOOL_MODE '{raw_mode}'. Expected 'mock' or 'real'.",
            details={"configured_mode": raw_mode},
        )
    return normalized  # type: ignore[return-value]


def normalize_tool_result(
    raw: Any,
    *,
    tool_name: str,
    mode: ToolMode,
    duration_ms: float,
) -> ToolResult:
    """Normalize a tool's return value into the shared ``ToolResult`` contract."""
    if isinstance(raw, ToolResult):
        result = raw
    elif isinstance(raw, list) and tool_name == "get_source_catalog":
        result = ToolResult(
            success=True,
            tool_name=tool_name,
            data={"sources": raw, "total_sources": len(raw)},
            evidence=[],
        )
    elif isinstance(raw, dict) and ("success" in raw or "ok" in raw):
        payload = dict(raw)
        if "success" not in payload and "ok" in payload:
            payload["success"] = bool(payload.pop("ok"))
        if "tool_name" not in payload and "tool" in payload:
            payload["tool_name"] = str(payload.pop("tool"))
        try:
            result = ToolResult.model_validate(payload)
        except ValidationError as exc:
            raise InvalidToolResultError(
                f"Tool '{tool_name}' returned an invalid ToolResult dict: {exc}",
                tool_name=tool_name,
            ) from exc
    elif isinstance(raw, BaseModel) and (hasattr(raw, "success") or hasattr(raw, "ok")):
        try:
            raw_evidence = [
                Evidence.model_validate(item, from_attributes=True)
                for item in getattr(raw, "evidence", [])
            ]
            is_ok = (
                bool(raw.success)
                if hasattr(raw, "success")
                else bool(raw.ok)
            )
            resolved_name = (
                getattr(raw, "tool_name", None)
                or getattr(raw, "tool", None)
                or tool_name
            )
            result = ToolResult(
                success=is_ok,
                tool_name=str(resolved_name),
                data=getattr(raw, "data", {}) or {},
                evidence=raw_evidence,
                error=getattr(raw, "error", None),
                metadata=dict(getattr(raw, "metadata", {}) or {}),
            )
        except Exception as exc:
            raise InvalidToolResultError(
                f"Tool '{tool_name}' returned an incompatible model: {exc}",
                tool_name=tool_name,
            ) from exc
    else:
        raise InvalidToolResultError(
            f"Tool '{tool_name}' must return a ToolResult (got {type(raw).__name__}).",
            tool_name=tool_name,
        )

    valid_evidence: list[Evidence] = []
    for ev in result.evidence:
        if assert_citation_format(ev.citation):
            valid_evidence.append(ev)
        else:
            repaired = repair_citation(ev.citation)
            if repaired is not None:
                logger.debug(
                    "Repaired citation format | tool=%s evidence_id=%s old=%r new=%r",
                    tool_name,
                    ev.evidence_id,
                    ev.citation,
                    repaired,
                )
                valid_evidence.append(ev.model_copy(update={"citation": repaired}))
            else:
                logger.warning(
                    "Dropping evidence with invalid citation format | "
                    "tool=%s evidence_id=%s citation=%r",
                    tool_name,
                    ev.evidence_id,
                    ev.citation,
                )

    merged_meta = dict(result.metadata)
    merged_meta["duration_ms"] = round(duration_ms, 2)
    merged_meta.setdefault("simulated", mode == "mock")

    return result.model_copy(
        update={
            "tool_name": tool_name,
            "mode": mode,
            "evidence": valid_evidence,
            "metadata": merged_meta,
        }
    )


class ToolRegistry:
    """Central registry managing investigation tool contracts, validation, and execution."""

    def __init__(
        self,
        mode: ToolMode | str | None = None,
        *,
        load_env: bool = True,
    ) -> None:
        self._mode: ToolMode = resolve_tool_mode(mode, load_env=load_env)
        self._tools: dict[str, ToolDefinition] = {}

    @property
    def mode(self) -> ToolMode:
        """Current execution mode (``mock`` or ``real``)."""
        return self._mode

    def set_mode(self, mode: ToolMode | str) -> None:
        """Switch execution mode between ``mock`` and ``real``."""
        self._mode = resolve_tool_mode(mode, load_env=False)
        logger.info("ToolRegistry mode switched to '%s'.", self._mode)

    def register(
        self,
        name: str,
        function: Callable[..., Any] | None = None,
        *,
        input_schema: type[BaseModel] | None = None,
        description: str | None = None,
        owner: ToolOwner = "developer-c",
        mock_function: Callable[..., Any] | None = None,
        mode_target: ToolMode = "real",
        replace: bool = False,
    ) -> ToolDefinition:
        """Register a new tool or attach an implementation to an existing contract.

        When ``name`` is already registered as a contract slot (e.g., from
        ``create_default_registry()``) and has no ``real_fn`` yet, calling
        ``registry.register(name=..., function=real_fn, input_schema=...)``
        safely attaches ``real_fn`` without modifying registry internals.
        """
        if name in self._tools:
            existing = self._tools[name]
            update_fields: dict[str, Any] = {}

            if function is not None:
                if mode_target == "real":
                    if existing.real_fn is not None and not replace:
                        raise DuplicateToolError(
                            f"Tool '{name}' already has a real implementation registered.",
                            tool_name=name,
                        )
                    update_fields["real_fn"] = function
                else:
                    if existing.mock_fn is not None and not replace:
                        raise DuplicateToolError(
                            f"Tool '{name}' already has a mock implementation registered.",
                            tool_name=name,
                        )
                    update_fields["mock_fn"] = function
            elif not replace:
                raise DuplicateToolError(
                    f"Tool '{name}' is already registered.",
                    tool_name=name,
                )

            if mock_function is not None:
                if existing.mock_fn is not None and not replace:
                    raise DuplicateToolError(
                        f"Tool '{name}' already has a mock implementation registered.",
                        tool_name=name,
                    )
                update_fields["mock_fn"] = mock_function

            if input_schema is not None and replace:
                update_fields["input_schema"] = input_schema
            if description is not None and replace:
                update_fields["description"] = description

            updated = existing.model_copy(update=update_fields)
            self._tools[name] = updated
            return updated

        if input_schema is None:
            raise ToolInputValidationError(
                f"Cannot register new tool '{name}' without an input_schema.",
                tool_name=name,
            )

        real_fn = function if (function is not None and mode_target == "real") else None
        mock_fn = mock_function or (
            function if (function is not None and mode_target == "mock") else None
        )

        definition = ToolDefinition(
            name=name,
            description=description or f"Tool '{name}'",
            owner=owner,
            input_schema=input_schema,
            mock_fn=mock_fn,
            real_fn=real_fn,
        )
        self._tools[name] = definition
        return definition

    def register_real(
        self,
        name: str,
        function: Callable[..., Any],
        *,
        replace: bool = False,
    ) -> ToolDefinition:
        """Attach Developer A or Developer B's real callable to an existing tool."""
        if name not in self._tools:
            raise UnknownToolError(
                f"Cannot attach real implementation: unknown tool '{name}'.",
                tool_name=name,
            )
        return self.register(name=name, function=function, mode_target="real", replace=replace)

    def register_mock(
        self,
        name: str,
        function: Callable[..., Any],
        *,
        replace: bool = False,
    ) -> ToolDefinition:
        """Attach or replace a deterministic mock callable for an existing tool."""
        if name not in self._tools:
            raise UnknownToolError(
                f"Cannot attach mock implementation: unknown tool '{name}'.",
                tool_name=name,
            )
        return self.register(name=name, function=function, mode_target="mock", replace=replace)

    def has_tool(self, name: str) -> bool:
        """Return True if a tool with ``name`` is registered."""
        return name in self._tools

    def get(self, name: str) -> ToolDefinition:
        """Return the ``ToolDefinition`` for ``name`` or raise ``UnknownToolError``."""
        if name not in self._tools:
            available = ", ".join(sorted(self._tools)) or "<none>"
            raise UnknownToolError(
                f"Unknown tool '{name}'. Registered tools: {available}",
                tool_name=name,
            )
        return self._tools[name]

    def list_tools(
        self,
        *,
        owner: ToolOwner | None = None,
        available_only: bool = False,
    ) -> list[ToolDefinition]:
        """List registered tool definitions, optionally filtered by owner or mode."""
        tools = list(self._tools.values())
        if owner is not None:
            tools = [t for t in tools if t.owner == owner]
        if available_only:
            tools = [t for t in tools if t.is_available(self._mode)]
        return tools

    def describe_tools(self) -> list[dict[str, Any]]:
        """Return JSON-serializable summaries of all registered tools."""
        return [tool.to_summary() for tool in self._tools.values()]

    def _prepare_call(
        self,
        name: str,
        arguments: dict[str, Any] | BaseModel | None,
    ) -> tuple[ToolDefinition, Callable[..., Any], dict[str, Any]]:
        definition = self.get(name)

        raw_args: dict[str, Any]
        if arguments is None:
            raw_args = {}
        elif isinstance(arguments, BaseModel):
            raw_args = arguments.model_dump()
        elif isinstance(arguments, dict):
            raw_args = arguments
        else:
            raise ToolInputValidationError(
                f"Arguments for tool '{name}' must be a dict or Pydantic model.",
                tool_name=name,
            )

        try:
            validated_model = definition.input_schema.model_validate(raw_args)
        except ValidationError as exc:
            raise ToolInputValidationError(
                f"Invalid arguments for tool '{name}': {exc}",
                tool_name=name,
            ) from exc

        fn = definition.mock_fn if self._mode == "mock" else definition.real_fn
        if fn is None:
            raise MissingToolImplementationError(
                f"Tool '{name}' has no {self._mode} implementation registered. "
                f"Register the {self._mode} function before calling it in '{self._mode}' mode.",
                tool_name=name,
            )

        validated_kwargs = {
            field_name: getattr(validated_model, field_name)
            for field_name in type(validated_model).model_fields
        }
        try:
            sig = inspect.signature(fn)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if not has_var_kw:
                validated_kwargs = {
                    k: v for k, v in validated_kwargs.items() if k in sig.parameters
                }
        except (TypeError, ValueError):
            pass
        logger.info(
            "Invoking tool | tool=%s mode=%s impl=%s.%s",
            name,
            self._mode,
            fn.__module__,
            getattr(fn, "__qualname__", type(fn).__name__),
        )
        return definition, fn, validated_kwargs

    def _finalize_result(
        self,
        name: str,
        raw_output: Any,
        started_at: float,
    ) -> ToolResult:
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        result = normalize_tool_result(
            raw_output,
            tool_name=name,
            mode=self._mode,
            duration_ms=duration_ms,
        )
        logger.info(
            "Tool executed | tool=%s mode=%s success=%s duration_ms=%.2f evidence_count=%d",
            name,
            self._mode,
            result.success,
            duration_ms,
            len(result.evidence),
        )
        return result

    def _handle_execution_error(
        self,
        name: str,
        exc: Exception,
        started_at: float,
        *,
        raise_on_error: bool,
    ) -> ToolResult:
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        logger.error(
            "Tool failed | tool=%s mode=%s duration_ms=%.2f error_type=%s",
            name,
            self._mode,
            duration_ms,
            type(exc).__name__,
        )
        if raise_on_error:
            if isinstance(exc, InvalidToolResultError):
                raise exc
            raise ToolExecutionError(
                f"Tool '{name}' failed in '{self._mode}' mode: {exc}",
                tool_name=name,
            ) from exc

        return ToolResult(
            success=False,
            tool_name=name,
            mode=self._mode,
            data={},
            evidence=[],
            error=f"{type(exc).__name__}: {exc}",
            metadata={"duration_ms": round(duration_ms, 2), "simulated": self._mode == "mock"},
        )

    def execute(
        self,
        name: str,
        arguments: dict[str, Any] | BaseModel | None = None,
        *,
        raise_on_error: bool = True,
    ) -> ToolResult:
        """Validate arguments and execute a tool synchronously."""
        _, fn, kwargs = self._prepare_call(name, arguments)
        started_at = time.perf_counter()

        try:
            if inspect.iscoroutinefunction(fn):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    raw_output = asyncio.run(fn(**kwargs))
                else:
                    raise ToolExecutionError(
                        f"Tool '{name}' is async; call 'await registry.aexecute(...)' "
                        "inside an active event loop.",
                        tool_name=name,
                    )
            else:
                raw_output = fn(**kwargs)
            return self._finalize_result(name, raw_output, started_at)
        except ToolExecutionError:
            raise
        except Exception as exc:
            return self._handle_execution_error(
                name, exc, started_at, raise_on_error=raise_on_error
            )

    async def aexecute(
        self,
        name: str,
        arguments: dict[str, Any] | BaseModel | None = None,
        *,
        raise_on_error: bool = True,
    ) -> ToolResult:
        """Validate arguments and execute either sync or async tools without blocking."""
        _, fn, kwargs = self._prepare_call(name, arguments)
        started_at = time.perf_counter()

        try:
            if inspect.iscoroutinefunction(fn):
                raw_output = await fn(**kwargs)
            else:
                raw_output = await asyncio.to_thread(fn, **kwargs)
            return self._finalize_result(name, raw_output, started_at)
        except Exception as exc:
            return self._handle_execution_error(
                name, exc, started_at, raise_on_error=raise_on_error
            )


def create_default_registry(
    mode: ToolMode | str | None = None,
    *,
    load_env: bool = True,
) -> ToolRegistry:
    """Create a ``ToolRegistry`` pre-populated with all agreed team tool contracts and mocks."""
    registry = ToolRegistry(mode=mode, load_env=load_env)

    # Developer A tools (Ingestion & Retrieval)
    registry.register(
        name="search_documents",
        description="Search ingested documents (PDF, DOCX, Markdown, TXT) using hybrid retrieval.",
        owner="developer-a",
        input_schema=SearchDocumentsInput,
        mock_function=mock_search_documents,
    )
    registry.register(
        name="search_comms",
        description="Search ingested Slack messages and emails for communications evidence.",
        owner="developer-a",
        input_schema=SearchCommsInput,
        mock_function=mock_search_comms,
    )
    registry.register(
        name="get_source_catalog",
        description="List indexed document and communication sources available for retrieval.",
        owner="developer-a",
        input_schema=GetSourceCatalogInput,
        mock_function=mock_get_source_catalog,
    )

    # Developer B tools (Structured Data, Logs, Entities & Evidence)
    registry.register(
        name="query_sql",
        description="Translate a natural-language question to validated SQL and return rows.",
        owner="developer-b",
        input_schema=QuerySqlInput,
        mock_function=mock_query_sql,
    )
    registry.register(
        name="run_validated_sql",
        description="Validate and execute a read-only SQL query against structured datasets.",
        owner="developer-b",
        input_schema=RunValidatedSqlInput,
        mock_function=mock_run_validated_sql,
    )
    registry.register(
        name="search_logs",
        description="Search structured audit and application logs with optional filters.",
        owner="developer-b",
        input_schema=SearchLogsInput,
        mock_function=mock_search_logs,
    )
    registry.register(
        name="resolve_entity",
        description="Resolve a person, vendor, or organization name/ID to a canonical entity.",
        owner="developer-b",
        input_schema=ResolveEntityInput,
        mock_function=mock_resolve_entity,
    )
    registry.register(
        name="build_timeline",
        description="Construct a chronological timeline of events for one or more entity IDs.",
        owner="developer-b",
        input_schema=BuildTimelineInput,
        mock_function=mock_build_timeline,
    )
    registry.register(
        name="get_schema_cards",
        description="Return dataset schema cards describing available tables and columns.",
        owner="developer-b",
        input_schema=GetSchemaCardsInput,
        mock_function=mock_get_schema_cards,
    )
    registry.register(
        name="verify_claims",
        description="Verify investigation claims against EvidenceStore citations.",
        owner="developer-b",
        input_schema=VerifyClaimsInput,
        mock_function=mock_verify_claims,
    )

    return registry


def register_developer_a_tools(registry: ToolRegistry) -> list[str]:
    """Attach Developer A's real retrieval implementations to ``registry``.

    Preserves Developer A's behavior, evidence IDs, and citations without
    modifying mock functions or silently falling back to mocks in real mode.
    """
    from core.retrieval.tools import get_source_catalog, search_comms, search_documents

    attached: list[str] = []
    for name, fn in (
        ("search_documents", search_documents),
        ("search_comms", search_comms),
        ("get_source_catalog", get_source_catalog),
    ):
        existing = registry.get(name)
        if existing.real_fn is None:
            registry.register_real(name, fn)
            attached.append(name)
    return attached


def register_developer_b_tools(registry: ToolRegistry) -> list[str]:
    """Attach Developer B's real structured, log, entity, timeline, and claim tools."""
    from core.agents.developer_b_adapters import (
        real_build_timeline,
        real_get_schema_cards,
        real_query_sql,
        real_resolve_entity,
        real_run_validated_sql,
        real_search_logs,
        real_verify_claims,
    )

    attached: list[str] = []
    for name, fn in (
        ("query_sql", real_query_sql),
        ("run_validated_sql", real_run_validated_sql),
        ("search_logs", real_search_logs),
        ("resolve_entity", real_resolve_entity),
        ("build_timeline", real_build_timeline),
        ("get_schema_cards", real_get_schema_cards),
        ("verify_claims", real_verify_claims),
    ):
        existing = registry.get(name)
        if existing.real_fn is None:
            registry.register_real(name, fn)
            attached.append(name)
    return attached


def create_integrated_registry(
    mode: ToolMode | str | None = None,
    *,
    load_env: bool = True,
) -> ToolRegistry:
    """Create a ``ToolRegistry`` with mocks plus Developer A and B real tools."""
    registry = create_default_registry(mode=mode, load_env=load_env)
    register_developer_a_tools(registry)
    register_developer_b_tools(registry)
    return registry
