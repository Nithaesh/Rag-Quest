"""Error hierarchy for Stage 2 central tool registry."""

from __future__ import annotations

from typing import Any


class ToolError(Exception):
    """Base exception for all tool registry and execution errors."""

    def __init__(
        self,
        message: str,
        *,
        tool_name: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.details = details or {}
        super().__init__(message)


class ToolModeError(ToolError):
    """Raised when an invalid tool execution mode is configured."""


class DuplicateToolError(ToolError):
    """Raised when attempting to register a duplicate tool without replace=True."""


class UnknownToolError(ToolError):
    """Raised when a requested tool name is not registered."""


class ToolInputValidationError(ToolError):
    """Raised when arguments fail validation against a tool's input schema."""


class MissingToolImplementationError(ToolError):
    """Raised in real mode when a tool has no real implementation registered."""


class InvalidToolResultError(ToolError):
    """Raised when a tool returns output that cannot be normalized to ToolResult."""


class ToolExecutionError(ToolError):
    """Raised when a registered tool implementation fails during execution."""
