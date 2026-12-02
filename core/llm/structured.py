"""Shared structured-output invocation with safe JSON-parsing fallback."""

from __future__ import annotations

import logging
import re
from typing import TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, ValidationError

from core.llm.exceptions import LLMError, LLMProviderExhaustedError, LLMToolCallError

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


def extract_json_object(raw_text: str) -> str:
    """Extract a JSON object from raw model output, stripping Markdown fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1)
    brace_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if brace_match:
        return brace_match.group(0)
    return cleaned


def _should_fallback_to_json_prompt(exc: LLMError) -> bool:
    if isinstance(exc, LLMToolCallError):
        return True
    if "NotImplementedError" in str(exc):
        return True
    if isinstance(exc, LLMProviderExhaustedError):
        return any(
            isinstance(inner, LLMToolCallError) or "NotImplementedError" in str(inner)
            for _, inner in exc.errors
        )
    return False


async def invoke_structured_with_fallback(
    llm: BaseChatModel,
    schema_cls: type[TModel],
    prompt: str,
) -> TModel:
    """Invoke ``llm`` with structured output and automatic JSON-prompt fallback.

    Falls back to JSON-schema prompting + Pydantic validation if the provider
    does not support tool calling or fails with ``LLMToolCallError`` (e.g.,
    Groq ``Tool choice is required, but model did not call a tool``).
    """
    structured_error: Exception | None = None
    try:
        structured = llm.with_structured_output(schema_cls)
        parsed = await structured.ainvoke(prompt)
        if isinstance(parsed, schema_cls):
            return parsed
        if isinstance(parsed, dict):
            return schema_cls.model_validate(parsed)
    except LLMError as exc:
        if not _should_fallback_to_json_prompt(exc):
            raise
        structured_error = exc
    except (NotImplementedError, OutputParserException, ValidationError, ValueError) as exc:
        structured_error = exc

    logger.debug(
        "Structured output fallback for %s (%s)",
        schema_cls.__name__,
        structured_error,
    )
    schema_hint = schema_cls.model_json_schema()
    fallback_prompt = (
        f"{prompt}\n\n"
        f"Respond ONLY with valid JSON matching this schema:\n{schema_hint}"
    )
    raw_msg = await llm.ainvoke(fallback_prompt)
    return schema_cls.model_validate_json(extract_json_object(raw_msg.text))
