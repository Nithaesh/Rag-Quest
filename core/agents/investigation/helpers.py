"""Deterministic helpers for data-first investigation, entity pivoting, validation, and scoring."""

from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from core.structured.nl2sql import _ID_PATTERNS

_CAPITALIZED_NAME_RE = re.compile(r"\b([A-Z][a-z]{2,}\s+[A-Z][a-z]{2,})\b")
_ID_TOKEN_RE = re.compile(r"\b([A-Z]{2,5}-\d+(?:-\d+)?)\b")
_CURRENCY_RE = re.compile(r"(?:₹|\$|INR|USD)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)

_ALLOWED_PROPER_PHRASES = frozenset(
    {
        "media wave",
        "wave interactive",
        "trust safety",
        "finance operations",
        "creator monetization",
        "cloud configuration",
        "q1",
        "q2",
        "q3",
        "q4",
    }
)


def format_inr(amount: float | int | Decimal | str) -> str:
    """Format a numeric amount with Indian digit grouping (e.g. ``₹4,20,000``)."""
    try:
        dec = Decimal(str(amount).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return str(amount)
    sign = "-" if dec < 0 else ""
    dec = abs(dec)
    whole = int(dec)
    frac = dec - whole
    s = str(whole)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        grouped = ",".join(reversed(groups)) + "," + last3
    else:
        grouped = s
    if frac > 0:
        frac_str = f"{frac:.2f}".lstrip("0")
        return f"{sign}₹{grouped}{frac_str}"
    return f"{sign}₹{grouped}"


def validate_hypothesis_against_context(statement: str, context_text: str) -> list[str]:
    """Return a list of ungrounded token reasons if ``statement`` invents names, IDs, or amounts."""
    reasons: list[str] = []
    ctx_low = context_text.lower()
    ctx_norm = re.sub(r"[,\s]+", "", context_text)

    for id_tok in _ID_TOKEN_RE.findall(statement):
        if id_tok.lower() not in ctx_low:
            reasons.append(f"ungrounded ID '{id_tok}'")

    for name in _CAPITALIZED_NAME_RE.findall(statement):
        if name.lower() in _ALLOWED_PROPER_PHRASES:
            continue
        if name.lower() not in ctx_low:
            reasons.append(f"ungrounded name '{name}'")

    for raw_amt in _CURRENCY_RE.findall(statement):
        digits_only = raw_amt.replace(",", "").split(".")[0]
        if digits_only and digits_only not in ctx_norm:
            reasons.append(f"ungrounded amount '{raw_amt}'")

    if ("$" in statement or "usd" in statement.lower()) and (
        "$" not in context_text and "usd" not in ctx_low
    ):
        reasons.append("ungrounded USD currency")

    return reasons


def extract_entity_ids(
    evidence_by_id: dict[str, dict[str, Any]],
    tool_results: list[dict[str, Any]],
) -> list[tuple[str, str, str]]:
    """Extract unique ``(table_name, column_name, entity_id)`` tuples from evidence & tool data."""
    extra_raw = os.getenv("INVESTIGATION_EXTRA_ID_PATTERNS", "").strip()
    patterns = list(_ID_PATTERNS)
    if extra_raw:
        for entry in extra_raw.split(";"):
            parts = entry.strip().split(":", 2)
            if len(parts) == 3:
                patterns.append((parts[0], parts[1], re.compile(parts[2], re.IGNORECASE)))

    blobs: list[str] = []
    for item in evidence_by_id.values():
        blobs.append(str(item.get("citation") or ""))
        blobs.append(str(item.get("content") or ""))
        blobs.append(str(item.get("source_id") or ""))
    for tr in tool_results:
        blobs.append(str(tr.get("data_preview") or ""))

    combined = "\n".join(blobs)
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for tbl, col, pat in patterns:
        for match in pat.findall(combined):
            val = str(match).upper()
            if val not in seen:
                seen.add(val)
                found.append((tbl, col, val))
    return found


_REFERENCE_TABLE_PREFIXES: frozenset[str] = frozenset({"AG-", "PRJ-", "INC-"})


def extract_primary_entities_from_sql(
    evidence_items: list[dict[str, Any]],
    *,
    max_rows: int = 3,
) -> list[str]:
    """Extract primary and FK entity IDs from the top answer-bearing SQL rows."""
    primary: list[str] = []
    seen: set[str] = set()
    sql_items = [
        ev for ev in evidence_items if str(ev.get("source_type") or "").upper() == "SQL"
    ]
    for ev in sql_items[:max_rows]:
        blob = f"{ev.get('citation', '')} {ev.get('content', '')}"
        for _, _, pat in _ID_PATTERNS:
            for m in pat.findall(blob):
                val = str(m).upper()
                # Skip reference table IDs (AG-, PRJ-, INC-) unless explicitly cited as FK
                if any(val.startswith(pref) for pref in _REFERENCE_TABLE_PREFIXES):
                    continue
                if val not in seen:
                    seen.add(val)
                    primary.append(val)
    return primary


def extract_scoped_pivots(
    evidence_by_id: dict[str, dict[str, Any]],
    primary_entities: list[str],
    *,
    already_pivoted: set[str] | None = None,
) -> list[tuple[str, str, str, str]]:
    """Return scoped ``(table, col, entity_id, reason)`` pivots.

    Only returns:
    1. Primary entities themselves (``reason="primary_entity"``).
    2. IDs that co-occur with a primary entity inside the same single evidence item
       (skipping generic multi-ID dumps with > 5 distinct IDs).
    Never pivots on reference tables (agencies, projects, incidents) unless FK of a primary item.
    """
    pivoted = already_pivoted or set()
    primary_set = {p.upper() for p in primary_entities if p}
    candidates: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()

    # 1. Primary entities first
    for pid in primary_entities:
        pid_u = pid.upper()
        if pid_u in pivoted or pid_u in seen:
            continue
        for tbl, col, pat in _ID_PATTERNS:
            if pat.fullmatch(pid_u):
                seen.add(pid_u)
                candidates.append((tbl, col, pid_u, "primary_entity"))
                break

    if not primary_set:
        return candidates

    # 2. IDs co-occurring with a primary entity inside the same evidence item
    for ev in evidence_by_id.values():
        blob = f"{ev.get('citation', '')} {ev.get('content', '')}"
        item_ids: list[tuple[str, str, str]] = []
        item_seen: set[str] = set()
        for tbl, col, pat in _ID_PATTERNS:
            for m in pat.findall(blob):
                val = str(m).upper()
                if val not in item_seen:
                    item_seen.add(val)
                    item_ids.append((tbl, col, val))

        # Skip generic lists/tables containing many unrelated IDs
        if len(item_seen) > 6:
            continue

        matched_primaries = [pid for pid in primary_set if pid in item_seen]
        if not matched_primaries:
            continue

        anchor_prim = matched_primaries[0]
        is_primary_sql = (
            str(ev.get("source_type") or "").upper() == "SQL"
            and any(pid in str(ev.get("citation") or "").upper() for pid in primary_set)
        )
        for tbl, col, val in item_ids:
            if val in pivoted or val in seen:
                continue
            if any(val.startswith(pref) for pref in _REFERENCE_TABLE_PREFIXES) and not is_primary_sql:
                continue
            seen.add(val)
            candidates.append((tbl, col, val, f"co_occurs_with:{anchor_prim}"))

    return candidates


def compute_hypothesis_confidence(
    supporting_ids: list[str],
    contradicting_ids: list[str],
    evidence_by_id: dict[str, dict[str, Any]],
) -> float:
    """Compute hypothesis confidence in [0.0, 1.0] from evidence count, diversity, and conflicts."""
    if not supporting_ids and not contradicting_ids:
        return 0.1
    source_types = {
        str(evidence_by_id.get(eid, {}).get("source_type") or "unknown").lower()
        for eid in supporting_ids
        if eid in evidence_by_id
    }
    sup_score = min(0.55, 0.18 * len(supporting_ids))
    div_score = min(0.35, 0.12 * len(source_types))
    conflict_penalty = min(0.45, 0.18 * len(contradicting_ids))
    raw = max(0.05, min(0.98, 0.1 + sup_score + div_score - conflict_penalty))
    return round(raw, 2)


def _sentence_bounded_excerpt(text: str, query_tokens: set[str], max_chars: int = 1200) -> str:
    """Return a sentence-bounded excerpt centered on the best-matching sentence."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    if not sents:
        return cleaned[:max_chars]
    best_idx = 0
    if query_tokens:
        best_idx = max(
            range(len(sents)),
            key=lambda i: sum(1 for tok in query_tokens if tok in sents[i].lower()),
        )
    best_sent = sents[best_idx]
    if len(best_sent) > max_chars:
        return best_sent[:max_chars].rstrip() + "..."
    chosen = [best_sent]
    total_len = len(best_sent)
    left, right = best_idx - 1, best_idx + 1
    while left >= 0 or right < len(sents):
        added = False
        if right < len(sents) and total_len + len(sents[right]) + 1 <= max_chars:
            chosen.append(sents[right])
            total_len += len(sents[right]) + 1
            right += 1
            added = True
        if left >= 0 and total_len + len(sents[left]) + 1 <= max_chars:
            chosen.insert(0, sents[left])
            total_len += len(sents[left]) + 1
            left -= 1
            added = True
        if not added:
            break
    return " ".join(chosen)


def format_evidence_map_ranked(
    evidence_by_id: dict[str, dict[str, Any]],
    *,
    query_text: str = "",
    max_items: int = 40,
    max_chars_per_item: int = 1200,
) -> str:
    """Rank evidence by relevance, group by source type, and preserve full/sentence-bounded text."""
    if not evidence_by_id:
        return "(no evidence collected yet)"

    query_tokens = {tok for tok in re.findall(r"[a-z0-9_-]{3,}", query_text.lower())}

    def _rank_key(pair: tuple[str, dict[str, Any]]) -> tuple[int, int, str]:
        eid, item = pair
        stype = str(item.get("source_type") or "").lower()
        is_sql = 1 if stype == "sql" else 0
        blob = f"{item.get('citation', '')} {item.get('content', '')}".lower()
        overlap = sum(1 for tok in query_tokens if tok in blob)
        return (-is_sql, -overlap, eid)

    ranked = sorted(evidence_by_id.items(), key=_rank_key)[:max_items]
    grouped: dict[str, list[str]] = {}
    for eid, item in ranked:
        stype = str(item.get("source_type") or "unknown").upper()
        content = str(item.get("content") or "").strip()
        if stype in {"EMAIL", "SLACK"}:
            content = content[:4000]
        elif stype != "SQL" and len(content) > max_chars_per_item:
            content = _sentence_bounded_excerpt(content, query_tokens, max_chars=max_chars_per_item)
        grouped.setdefault(stype, []).append(
            f"- evidence_id={eid} | citation={item.get('citation')}\n  content: {content}"
        )

    sections: list[str] = []
    for stype, lines in grouped.items():
        sections.append(f"[{stype}]\n" + "\n".join(lines))
    if len(evidence_by_id) > max_items:
        omitted = len(evidence_by_id) - max_items
        sections.append(f"... ({omitted} additional evidence item(s) omitted for brevity)")
    return "\n\n".join(sections)
