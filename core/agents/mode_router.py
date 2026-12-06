"""Automatic Ask vs. Investigate mode routing for universal datasets."""

from __future__ import annotations

import re
from typing import Literal

QueryMode = Literal["ask", "investigate"]

_INVESTIGATE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:root\s+cause|forensic|audit|investigat|anomal|fraud|tamper|covert)\b", re.I), "forensic/audit signal"),
    (re.compile(r"\b(?:violat|contradict|discrepanc|mismatch|unauthorized|bypass|despite|breach|incident)\b", re.I), "violation/discrepancy signal"),
    (re.compile(r"\b(?:timeline|reconcil|who\s+approved|who\s+authorized|who\s+made|who\s+warned|sla|exceeded)\b", re.I), "multi-source accountability/timeline signal"),
    (re.compile(r"\b(?:why\s+did\s+.+\s+(?:fail|spike|drop|lose|suspend|throttle))\b", re.I), "causal failure investigation"),
    (re.compile(r"\b[A-Z]{2,6}-\d{2,}(?:-\d{2,})?\b"), "structured entity identifier"),
)

_ASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:explain|summarize|summarise|describe|define|outline|list|walk\s+me\s+through)\b", re.I),
    re.compile(r"^\s*(?:what\s+is|what\s+are|how\s+does|how\s+do|can\s+you\s+explain|tell\s+me\s+about)\b", re.I),
    re.compile(r"\b(?:from\s+the\s+pdf|in\s+the\s+(?:pdf|document|doc|file|paper|manual)|overview|key\s+takeaways|concepts?)\b", re.I),
)


def classify_query_mode(question: str) -> tuple[QueryMode, str]:
    """Classify a user question into ``ask`` (normal RAG) or ``investigate`` (deep multi-source)."""
    q = (question or "").strip()
    if not q:
        return "ask", "empty query defaults to Ask"

    inv_hits: list[str] = []
    for pat, label in _INVESTIGATE_PATTERNS:
        if pat.search(q):
            inv_hits.append(label)

    ask_hits = any(pat.search(q) for pat in _ASK_PATTERNS)

    if inv_hits and not (ask_hits and len(inv_hits) == 1 and inv_hits[0] == "structured entity identifier"):
        return "investigate", f"Detected {inv_hits[0]}"
    if ask_hits:
        return "ask", "Explanatory / document-Q&A phrasing"
    if len(q.split()) <= 10 and "?" in q:
        return "ask", "Concise factual/explanatory question"
    return "investigate", "Complex multi-part query"
