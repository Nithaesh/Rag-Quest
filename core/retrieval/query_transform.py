"""LLM-assisted query rewriting for recall expansion with graceful fallback."""

from __future__ import annotations

import contextlib
import json
import logging
import re
from typing import Any

from core.llm.factory import get_llm

logger = logging.getLogger(__name__)

_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s*")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_REWRITE_SYSTEM_PROMPT = (
    "You generate concise search query variants for an enterprise investigation archive "
    "(documents, emails, Slack messages). Produce 2 to 3 alternative search queries that "
    "preserve exact entity IDs, names, dates, and technical terms while adding useful "
    "synonyms or phrasing variants. Return ONLY a JSON array of strings."
)


def _extract_response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    text_attr = getattr(response, "text", None)
    if isinstance(text_attr, str):
        return text_attr
    return str(response or "")


def _parse_variants(raw_text: str) -> list[str]:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    if not cleaned:
        return []

    # Try JSON array first.
    if cleaned.startswith("["):
        try:
            loaded = json.loads(cleaned)
            if isinstance(loaded, list):
                return [str(item).strip() for item in loaded if str(item).strip()]
        except json.JSONDecodeError:
            pass

    # Fallback: parse line-by-line (numbered or bulleted lists).
    variants: list[str] = []
    for line in cleaned.splitlines():
        candidate = _LIST_PREFIX_RE.sub("", line).strip()
        if (
            len(candidate) >= 2
            and candidate[0] in ('"', "'")
            and candidate[-1] == candidate[0]
        ):
            candidate = candidate[1:-1].strip()
        if candidate:
            variants.append(candidate)
    return variants


def rewrite_query(
    query: str,
    *,
    num_rewrites: int = 3,
    llm: Any | None = None,
    use_cache: bool = True,
) -> list[str]:
    """Generate 2-3 search query variants via core.llm.factory, falling back cleanly.

    Always returns a list beginning with the normalized original query. If LLM
    credentials or providers are unavailable or raise any error, logs a warning
    and returns ``[original_query]`` without crashing retrieval.
    """
    if not isinstance(query, str):
        return []
    original = query.strip()
    if not original:
        return []
    if num_rewrites < 1:
        return [original]

    target_rewrites = min(max(num_rewrites, 1), 3)
    owns_llm = llm is None
    active_llm = llm

    try:
        if active_llm is None:
            active_llm = get_llm(task="fast", use_cache=use_cache)

        prompt = (
            f"{_REWRITE_SYSTEM_PROMPT}\n\n"
            f"Original query: {original}\n"
            f"Generate {target_rewrites} search query variants:"
        )
        raw_response = active_llm.invoke(prompt)
        raw_text = _extract_response_text(raw_response)
        parsed = _parse_variants(raw_text)
    except Exception as exc:
        logger.warning(
            "Query rewriting unavailable for %r (%s: %s); falling back to original query.",
            original,
            type(exc).__name__,
            exc,
        )
        return [original]
    finally:
        if owns_llm and active_llm is not None and hasattr(active_llm, "close"):
            with contextlib.suppress(Exception):
                active_llm.close()

    results: list[str] = [original]
    seen_lower: set[str] = {original.lower()}
    for item in parsed:
        normalized = " ".join(item.split())
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        results.append(normalized)
        if len(results) >= 1 + target_rewrites:
            break

    return results
