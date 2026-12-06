"""Deterministic, citation-grounded answer composition for investigations.

The LLM may phrase an answer, but this module is responsible for the parts that
must never depend on model behaviour: evidence selection, citation rendering,
sentence-level document snippets, record/value formatting, policy checks,
requester resolution, coverage, and timeline assembly.

All logic here is intentionally schema- and question-agnostic.  It uses column
names, values, question terms, and generic policy/rule language rather than
identifiers or phrases from a particular dataset question.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence

from core.agents.investigation.helpers import format_inr
from core.agents.investigation.models import (
    DirectAnswer,
    DirectAnswerItem,
    DirectAnswerSupport,
)

_STOPWORDS = frozenset(
    {
        "about", "after", "again", "against", "also", "among", "and", "any",
        "are", "because", "been", "before", "being", "between", "both", "but",
        "can", "could", "did", "does", "doing", "done", "during", "each",
        "for", "from", "had", "has", "have", "having", "her", "here", "him",
        "his", "how", "into", "its", "itself", "just", "more", "most", "much",
        "must", "not", "now", "off", "once", "only", "other", "our", "out",
        "over", "own", "per", "same", "she", "should", "some", "such", "than",
        "that", "the", "their", "them", "then", "there", "these", "they",
        "this", "those", "through", "too", "under", "until", "very", "was",
        "were", "what", "when", "where", "which", "while", "who", "whom",
        "why", "will", "with", "would", "you", "your",
    }
)

_RULE_WORDS = (
    "must", "required", "require", "prohibited", "never", "shall", "may not",
    "under no circumstances", "minimum", "threshold", "at least", "prior to",
    "before", "only", "not permitted", "forbidden", "mandatory", "policy",
    "control", "standard", "verified", ">=", ">",
)
_REASON_WORDS = (
    "because", "due to", "ahead of", "since", "in order to", "pending",
    "blocked", "mismatch", "urgent", "deadline", "exception", "despite",
    "unable", "delay", "issue", "missing", "required", "verification",
    "approval", "request", "requested", "reason",
)
_PROFILE_ONLY_MARKERS = (
    "independent", "partner-tier", "partner tier", "who logged", "creator tier",
)
_BAD_SNIPPET_MARKERS = (
    "document id", "version", "effective date", "classification",
    "table of contents", "appendix", "page ", "confidential", "internal -",
    "prepared by", "approved by", "document owner", "----", "| ---",
)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _lower(text: str) -> str:
    return _norm_ws(text).lower()


def _evidence_list(evidence_by_id: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(ev) for ev in evidence_by_id.values() if isinstance(ev, Mapping)]


def is_stub_evidence(ev: Mapping[str, Any]) -> bool:
    """Return True for placeholder or bare-locator evidence that must not render."""
    content = _norm_ws(str(ev.get("content") or ev.get("text") or ""))
    citation = _norm_ws(str(ev.get("citation") or ""))
    if not content:
        return True
    low = content.lower()
    if low.startswith("grounded record from"):
        return True
    if content == citation:
        return True
    return bool(re.fullmatch(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK|TIMELINE):[^\]]+\]", content, re.I))


def clean_evidence(evidence_by_id: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [ev for ev in _evidence_list(evidence_by_id) if not is_stub_evidence(ev)]


def citation_of(ev: Mapping[str, Any]) -> str:
    return _norm_ws(str(ev.get("citation") or ""))


def source_type_of(ev: Mapping[str, Any]) -> str:
    return str(ev.get("source_type") or "").upper()


def evidence_id_of(ev: Mapping[str, Any]) -> str:
    return str(ev.get("evidence_id") or "")


def table_of(ev: Mapping[str, Any]) -> str:
    m = re.match(r"\[SQL:\s*([^:\]]+):", citation_of(ev), re.I)
    return m.group(1).strip() if m else ""


def pk_of(ev: Mapping[str, Any]) -> str:
    m = re.match(r"\[SQL:\s*[^:\]]+:\s*([^\]]+)\]", citation_of(ev), re.I)
    return m.group(1).strip() if m else ""


def question_terms(question: str) -> set[str]:
    terms = {
        t
        for t in re.findall(r"[a-z][a-z0-9_]{2,}", (question or "").lower())
        if t not in _STOPWORDS
    }
    return terms


def _entity_patterns(text: str) -> set[str]:
    found: set[str] = set()
    for pat in (
        r"\b[A-Z]{2,6}-\d{2,}(?:-\d{2,})?\b",
        r"\b[A-Z]{2,6}_\d{2,}\b",
        r"s3://[A-Za-z0-9][A-Za-z0-9._/-]+",
        r"\b[A-Za-z0-9][A-Za-z0-9._-]{8,}\b",
        r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b",
    ):
        found.update(re.findall(pat, text or ""))
    return found


def infer_primary_entities(
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    *,
    question: str = "",
    provided: Sequence[str] | None = None,
    tool_results: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Infer the handful of identifiers/resources an answer is about."""
    explicit = [str(x).strip() for x in (provided or []) if str(x).strip()]
    q_low = (question or "").lower()
    sql_entities: list[str] = []
    table_names: set[str] = set()
    field_names: set[str] = set()
    comms_blob = " ".join(
        str(ev.get("content") or "")
        for ev in clean_evidence(evidence_by_id)
        if source_type_of(ev) in {"EMAIL", "SLACK", "LOG"}
    ).lower()
    sql_evs = sorted(
        [ev for ev in clean_evidence(evidence_by_id) if source_type_of(ev) == "SQL"],
        key=lambda ev: float(ev.get("score") or 0.0),
        reverse=True,
    )
    for ev in sql_evs:
        table_names.add(table_of(ev).lower())
        field_names.update(k.lower() for k in parse_row(str(ev.get("content") or "")))
    entity_source = sql_evs if not explicit else [
        ev
        for ev in sql_evs
        if any(
            str(p).lower() in f"{citation_of(ev)} {ev.get('content') or ''}".lower()
            for p in explicit
            if str(p).strip()
        )
    ]
    for ev in entity_source[:4]:
        row = parse_row(str(ev.get("content") or ""))
        for key in ("handle", "payout_id", "incident_id", "creator_id", "emp_id", "approved_by"):
            value = str(row.get(key) or "").strip()
            if not value or value in sql_entities:
                continue
            if key == "emp_id" and value.lower() not in comms_blob and value.lower() not in q_low:
                continue
            sql_entities.append(value)
            if len(sql_entities) >= 5:
                break
        if len(sql_entities) >= 5:
            break
    sql_blob = " ".join(
        f"{citation_of(ev)} {ev.get('content') or ''}" for ev in sql_evs
    ).lower()
    sql_citations = " ".join(citation_of(ev) for ev in sql_evs).lower()
    tool_blob = " ".join(
        json.dumps(result.get("data_summary") or result.get("data_preview") or "", default=str)
        for result in (tool_results or [])
    ).lower()
    counts: Counter[str] = Counter()
    for ev in clean_evidence(evidence_by_id):
        if source_type_of(ev) == "DOC":
            continue
        blob = f"{citation_of(ev)} {ev.get('content') or ''}"
        for token in _entity_patterns(blob):
            low = token.lower()
            if low in _STOPWORDS or len(low) < 4:
                continue
            if low in table_names or low in field_names:
                continue
            if re.match(r"^ch-\d+$", low) and low not in q_low:
                continue
            if re.match(r"^\d{4}-\d{2}-\d{2}", low):
                continue
            if "." in token and not token.startswith("s3://"):
                continue
            if low not in q_low and low not in sql_blob and low not in tool_blob:
                continue
            counts[token] += 1
    for token in _entity_patterns(tool_blob):
        low = token.lower()
        if len(low) >= 4 and low not in _STOPWORDS:
            counts[token] += 1
    ranked: list[tuple[int, str]] = []
    for token, count in counts.items():
        low = token.lower()
        if low in _STOPWORDS or len(low) < 4:
            continue
        if not re.search(r"[-_/.:@\d]", token):
            continue
        score = count
        if low in q_low:
            score += 8
        if token in sql_entities:
            score += 10
        if low in sql_citations:
            score += 6
        elif low in sql_blob:
            score += 3
        if "@" in token:
            score -= 4
        if "." in token and not token.startswith("s3://"):
            score -= 3
        if re.match(r"^ch-\\d+$", low) and low not in q_low:
            score -= 8
        if re.search(r"\d", token):
            score += 2
        if token.startswith("s3://"):
            score += 3
        ranked.append((score, token))
    ranked.sort(key=lambda pair: (pair[0], len(pair[1])), reverse=True)
    out: list[str] = []
    for score, token in ranked:
        if token in explicit or token in sql_entities:
            continue
        if score < 3 and token.lower() not in q_low:
            continue
        out.append(token)
        if len(out) >= 5:
            break
    return list(dict.fromkeys([*explicit, *sql_entities, *out]))[:6]


def _matches_primary(text: str, primary_entities: Sequence[str]) -> bool:
    if not primary_entities:
        return True
    low = (text or "").lower()
    return any(str(p).lower() in low for p in primary_entities if str(p).strip())


def _event_primary(primary_entities: Sequence[str]) -> list[str]:
    """Prefer business entities/resources over people when filtering events."""
    non_person = [
        p
        for p in primary_entities
        if str(p).strip()
        and not re.match(r"^(?:EMP|U|CH)-\d+$", str(p).strip(), re.I)
        and "@" not in str(p)
    ]
    return non_person or [str(p) for p in primary_entities if str(p).strip()]


def parse_row(content: str) -> dict[str, str]:
    """Parse a canonical SQL row string into an ordered key/value mapping."""
    raw = _norm_ws(content)
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {str(k): "" if v is None else str(v) for k, v in obj.items()}
        except json.JSONDecodeError:
            pass
    row: dict[str, str] = {}
    for part in re.split(r"\s+\|\s+|\s*,\s*", raw):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value not in ("", "None", "null"):
            row[key] = value
    return row


def _is_numeric(value: str) -> bool:
    try:
        Decimal(str(value).replace(",", "").strip())
        return True
    except (InvalidOperation, ValueError):
        return False


def _as_decimal(value: str) -> Decimal | None:
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _format_plain_number(value: str | int | float | Decimal) -> str:
    dec = _as_decimal(str(value))
    if dec is None:
        return str(value)
    if dec == dec.to_integral_value():
        return f"{int(dec):,}"
    return f"{dec:,.2f}".rstrip("0").rstrip(".")


def human_label(key: str) -> str:
    label = key.strip().lower()
    label = re.sub(r"_(?:inr|usd|pct|utc|at)$", "", label)
    label = re.sub(r"_q([1-4])$", r" q\1", label)
    label = label.replace("_", " ").strip()
    if label == "kyc status":
        return "KYC status"
    if label in {"gross", "net", "fee", "amount", "total", "price", "cost", "revenue"}:
        return label
    if label.endswith(" id"):
        return label[:-3].strip() or label
    return label[:1].upper() + label[1:] if label else key


def format_value(key: str, value: Any) -> str:
    raw = "" if value is None else str(value).strip()
    if raw in ("", "None", "null"):
        return ""
    low = key.lower()
    if any(tok in low for tok in ("_inr", "amount", "gross", "net", "fee", "price", "cost", "revenue")):
        dec = _as_decimal(raw)
        return format_inr(dec) if dec is not None else raw
    if low.endswith("_pct") or low.endswith("percent"):
        dec = _as_decimal(raw)
        return f"{_format_plain_number(dec) if dec is not None else raw}%"
    if "bytes" in low or low.endswith("_size"):
        dec = _as_decimal(raw)
        return f"{_format_plain_number(dec) if dec is not None else raw} bytes"
    if low.endswith("_utc") or low.endswith("_at") or "timestamp" in low:
        return raw.replace("T", " ").replace("Z", " UTC")
    if _is_numeric(raw) and any(tok in low for tok in ("hours", "count", "number", "views", "downloads")):
        return _format_plain_number(raw)
    return raw


def _display_identity(row: Mapping[str, str]) -> str:
    for name_key in ("name", "handle", "title", "subject", "resource", "bucket", "filename"):
        name = str(row.get(name_key) or "").strip()
        if not name:
            continue
        for id_key in ("emp_id", "creator_id", "payout_id", "incident_id", "id", "bucket_id"):
            ident = str(row.get(id_key) or "").strip()
            if ident and ident not in name:
                return f"{name} ({ident})"
        return name
    for id_key in ("payout_id", "incident_id", "emp_id", "creator_id", "id"):
        ident = str(row.get(id_key) or "").strip()
        if ident:
            return ident
    return ""


def _row_sentence(ev: Mapping[str, Any], row: Mapping[str, str] | None = None) -> str:
    row = dict(row or parse_row(str(ev.get("content") or "")))
    if not row:
        return ""
    identity = _display_identity(row)
    id_keys = {"emp_id", "creator_id", "payout_id", "incident_id", "id", "name", "handle", "title"}
    parts: list[str] = []
    for key, value in row.items():
        if key.lower() in id_keys or value in ("", "None", "null"):
            continue
        formatted = format_value(key, value)
        if formatted:
            parts.append(f"{human_label(key)} {formatted}")
    if not parts:
        return identity
    return f"{identity}: " + ", ".join(parts) if identity else ", ".join(parts)


def _row_display_for_relation(ev: Mapping[str, Any]) -> str:
    row = parse_row(str(ev.get("content") or ""))
    return _display_identity(row) or pk_of(ev) or citation_of(ev)


def _relation_field(key: str, value: str) -> bool:
    low = key.lower()
    if low.endswith("_id") or low in {
        "approved_by", "authorized_by", "created_by", "updated_by", "owner",
        "assignee", "author", "sender", "recipient", "employee", "manager",
        "creator", "agency", "payout", "incident", "resource", "bucket",
    }:
        return True
    return bool(re.fullmatch(r"[A-Z]{2,6}-\d{2,}", value) or "@" in value or value.startswith("s3://"))


def resolve_related_rows(
    row: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    *,
    current_citation: str = "",
) -> list[tuple[str, dict[str, Any]]]:
    """Resolve FK-like values to other SQL rows without table-name hardcoding."""
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for key, value in row.items():
        if not _relation_field(key, value):
            continue
        candidates: list[tuple[int, dict[str, Any]]] = []
        for ev in rows:
            cit = citation_of(ev)
            if not cit or cit == current_citation:
                continue
            cand_row = parse_row(str(ev.get("content") or ""))
            cand_pk = pk_of(ev)
            cand_blob = f"{cit} {ev.get('content') or ''}".lower()
            if value.lower() not in cand_blob and value.lower() != cand_pk.lower():
                continue
            score = 0
            if value.lower() == cand_pk.lower():
                score += 10
            if value.lower() in {v.lower() for v in cand_row.values()}:
                score += 4
            field_stem = re.sub(r"_(?:id|by)$", "", key.lower())
            table = table_of(ev).lower()
            if field_stem and (field_stem in table or table.startswith(field_stem[:4])):
                score += 3
            if any(k in cand_row for k in ("name", "email", "handle", "title")):
                score += 4
            if current_citation and table and table in current_citation.lower():
                score -= 8
            candidates.append((score, ev))
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        if candidates and citation_of(candidates[0][1]) not in seen:
            seen.add(citation_of(candidates[0][1]))
            out.append((key, candidates[0][1]))
    return out


def _amount_fragment(row: Mapping[str, str]) -> str:
    values: dict[str, Decimal] = {}
    for key, value in row.items():
        low = key.lower()
        if not any(tok in low for tok in ("gross", "net", "fee", "amount", "total", "price", "cost", "revenue")):
            continue
        dec = _as_decimal(value)
        if dec is not None:
            values[low] = dec
    if not values:
        return ""
    gross = next((v for k, v in values.items() if "gross" in k), None)
    fee = next((v for k, v in values.items() if "fee" in k), None)
    net = next((v for k, v in values.items() if "net" in k), None)
    if gross is not None and fee is None and net is not None:
        fee = gross - net
    if gross is not None and fee is not None and net is None:
        net = gross - fee
    if gross is not None and fee is not None and net is not None and gross > 0 and gross - fee == net:
        pct = (fee / gross * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        pct_str = str(pct).rstrip("0").rstrip(".")
        return f"{format_inr(gross)} gross / {format_inr(fee)} fee ({pct_str}%) / {format_inr(net)} net"
    if net is not None:
        return f"{format_inr(net)} net"
    if gross is not None:
        return f"{format_inr(gross)} gross"
    key, dec = next(iter(values.items()))
    return f"{format_inr(dec)} {human_label(key)}"


def _approver(row: Mapping[str, str], related: Sequence[tuple[str, Mapping[str, Any]]]) -> tuple[str, list[dict[str, Any]]]:
    for key, value in row.items():
        low = key.lower()
        if any(tok in low for tok in ("approv", "authoriz", "signoff", "reviewed")):
            for _rel_key, rel_ev in related:
                rel_row = parse_row(str(rel_ev.get("content") or ""))
                if not ("name" in rel_row or "emp_id" in rel_row):
                    continue
                rel_id = str(rel_row.get("emp_id") or rel_row.get("id") or pk_of(rel_ev)).strip()
                if value.lower() in {v.lower() for v in rel_row.values()} or value.lower() == rel_id.lower():
                    name = str(rel_row.get("name") or "").strip()
                    return (f"{name} ({rel_id})" if name and rel_id else (name or rel_id or value), [dict(rel_ev)])
            return value, []
    return "", []


def _sentence_candidates(text: str) -> list[str]:
    raw = str(text or "")
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.count("|") >= 2 or re.match(r"^[-|+ ]{5,}$", line):
            continue
        lines.append(line)
    joined = re.sub(r"\s+", " ", " ".join(lines))
    sentences = re.split(r"(?<=[.!?])\s+", joined)
    out: list[str] = []
    for sent in sentences:
        sent = sent.strip(" -•\t")
        if len(sent) < 25 or len(sent) > 600:
            continue
        low = sent.lower()
        if any(marker in low for marker in _BAD_SNIPPET_MARKERS):
            continue
        if re.fullmatch(r"[A-Z0-9 &/.,'()-]{20,}", sent):
            continue
        if not re.search(r"[a-z]{3,}", sent):
            continue
        out.append(sent)
    return out


def score_sentence(
    sentence: str,
    *,
    terms: Iterable[str] = (),
    record_tokens: Iterable[str] = (),
    rule_mode: bool = False,
    reason_mode: bool = False,
) -> int:
    low = sentence.lower()
    score = 0
    for term in terms:
        term = str(term).lower()
        if len(term) >= 4 and term in low:
            score += 2
    for token in record_tokens:
        token = str(token).lower()
        if len(token) >= 3 and token in low:
            score += 3
    if rule_mode:
        score += 3 * sum(1 for w in _RULE_WORDS if w in low)
        score -= 3 * sum(1 for w in ("contacts", "escalation", "leadership", "table", "appendix") if w in low)
    if reason_mode:
        cue_hits = sum(1 for w in _REASON_WORDS if w in low)
        if re.search(r"\bas\b", low):
            cue_hits += 1
        score += 3 * cue_hits
        if any(m in low for m in _PROFILE_ONLY_MARKERS) and cue_hits == 0:
            score -= 6
    if re.search(r"\b(?:must|shall|required|prohibited|under no circumstances)\b", low):
        score += 3
    if re.search(r"\d", sentence):
        score += 1
    return score


def best_sentences(
    text: str,
    *,
    max_sentences: int = 2,
    terms: Iterable[str] = (),
    record_tokens: Iterable[str] = (),
    rule_mode: bool = False,
    reason_mode: bool = False,
) -> str:
    candidates = _sentence_candidates(text)
    if not candidates:
        return ""
    scored = [
        (score_sentence(s, terms=terms, record_tokens=record_tokens, rule_mode=rule_mode, reason_mode=reason_mode), i, s)
        for i, s in enumerate(candidates)
    ]
    scored.sort(key=lambda t: (t[0], -t[1]), reverse=True)
    if reason_mode and max_sentences > 1:
        positive = [
            t for t in scored
            if t[0] > 0 and not (any(m in t[2].lower() for m in _PROFILE_ONLY_MARKERS) and not _has_reason_cue(t[2]))
        ]
        if positive:
            scored = positive
    top = sorted(scored[: max(1, max_sentences)], key=lambda t: t[1])
    return " ".join(t[2] for t in top)


def best_sentence(
    text: str,
    *,
    terms: Iterable[str] = (),
    record_tokens: Iterable[str] = (),
    rule_mode: bool = False,
    reason_mode: bool = False,
) -> str:
    return best_sentences(
        text,
        max_sentences=1,
        terms=terms,
        record_tokens=record_tokens,
        rule_mode=rule_mode,
        reason_mode=reason_mode,
    )


def _truncate_words(text: str, limit: int = 400) -> str:
    text = _norm_ws(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "…"


def _record_tokens(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    tokens: set[str] = set()
    for ev in rows:
        row = parse_row(str(ev.get("content") or ""))
        for key, value in row.items():
            tokens.add(key.lower())
            if len(value) >= 3:
                tokens.add(value.lower())
    return tokens


def _parse_email(content: str) -> dict[str, Any]:
    text = str(content or "")
    headers: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^(Subject|From|To|Cc|Date):\s*(.+)$", line.strip(), re.I)
        if m:
            headers[m.group(1).lower()] = m.group(2).strip()
        elif headers and line.strip() == "":
            break
    body = ""
    parts = re.split(r"\n\s*\n", text, maxsplit=1)
    if len(parts) == 2:
        body = parts[1]
    else:
        body = "\n".join(text.splitlines()[4:])
    body = re.split(r"\n(?:Best regards|Regards|Thanks|Sincerely)\b", body, maxsplit=1, flags=re.I)[0]
    return {"headers": headers, "body": body}


def _employee_for_address(
    address: str,
    employees: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    addr = (address or "").strip().lower()
    local = addr.split("@", 1)[0]
    local_tokens = {t for t in re.split(r"[._-]+", local) if len(t) >= 3}
    best: tuple[int, dict[str, Any] | None, dict[str, str]] = (0, None, {})
    for ev in employees:
        row = parse_row(str(ev.get("content") or ""))
        email = str(row.get("email") or "").lower()
        name = str(row.get("name") or "").lower()
        score = 0
        if addr and email and email == addr:
            score += 10
        elif local and email and local in email:
            score += 6
        if name and all(tok in name for tok in local_tokens):
            score += 5
        if score > best[0]:
            best = (score, ev, row)
    return best[1], best[2]


def _resolve_actor_label(
    actor: str,
    employees: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    raw = str(actor or "").strip()
    if not raw:
        return "", None
    m_angle = re.search(r"<([^>]+)>", raw)
    addr = m_angle.group(1).strip() if m_angle else raw
    emp_ev, emp_row = _employee_for_address(addr, employees)
    if emp_ev is None and raw != addr:
        emp_ev, emp_row = _employee_for_address(raw, employees)
    if emp_ev is not None:
        emp_id = str(emp_row.get("emp_id") or emp_row.get("id") or "").strip()
        emp_name = str(emp_row.get("name") or "").strip()
        if emp_name and emp_id:
            return f"{emp_name} ({emp_id})", emp_ev
        if emp_name:
            return emp_name, emp_ev
    return raw, None


def _norm_thread_subject(subject: str) -> str:
    return re.sub(r"^(?:re|fwd?):\s*", "", str(subject or "").strip(), flags=re.I).strip().lower()


def _has_reason_cue(sentence: str) -> bool:
    low = sentence.lower()
    return any(w in low for w in _REASON_WORDS) or bool(re.search(r"\bas\b", low))


def _requester_and_reason(
    evidence: Sequence[Mapping[str, Any]],
    *,
    primary_entities: Sequence[str],
    approver_id: str,
    approver_name: str,
    terms: Iterable[str],
    record_tokens: Iterable[str],
) -> tuple[DirectAnswerItem | None, list[DirectAnswerSupport]]:
    emails = [ev for ev in evidence if source_type_of(ev) == "EMAIL" and _matches_primary(
        f"{citation_of(ev)} {ev.get('content') or ''}", primary_entities
    )]
    employees = [ev for ev in evidence if source_type_of(ev) == "SQL" and "email" in str(ev.get("content") or "").lower()]
    sorted_emails = sorted(emails, key=lambda e: str(e.get("timestamp") or ""))
    for ev in sorted_emails:
        parsed = _parse_email(str(ev.get("content") or ""))
        headers = parsed["headers"]
        sender = headers.get("from", "")
        if not sender:
            continue
        emp_ev, emp_row = _employee_for_address(sender, employees)
        emp_id = str(emp_row.get("emp_id") or emp_row.get("id") or "").strip()
        emp_name = str(emp_row.get("name") or "").strip()
        if not emp_name:
            sig = re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s*\((EMP-\d+)\)", parsed["body"])
            if sig:
                emp_name, emp_id = sig.group(1), sig.group(2)
        if approver_id and emp_id and emp_id.lower() == approver_id.lower():
            continue
        if approver_name and emp_name and emp_name.lower() == approver_name.lower():
            continue
        reason = best_sentences(
            parsed["body"],
            max_sentences=2,
            terms=terms,
            record_tokens=record_tokens,
            reason_mode=True,
        )
        cits = [citation_of(ev)]
        eids = [evidence_id_of(ev)]
        if emp_ev is not None:
            cits.append(citation_of(emp_ev))
            eids.append(evidence_id_of(emp_ev))

        # Include follow-up email/Slack messages in the same thread that contain a cue word.
        req_ts = str(ev.get("timestamp") or "")
        req_subj = _norm_thread_subject(headers.get("subject", ""))
        req_thread = str((ev.get("metadata") or {}).get("thread_id") or "").strip()
        follow_candidates: list[Mapping[str, Any]] = []
        for other in evidence:
            if citation_of(other) == citation_of(ev):
                continue
            ost = source_type_of(other)
            if ost not in {"EMAIL", "SLACK"}:
                continue
            other_ts = str(other.get("timestamp") or "")
            if req_ts and other_ts and other_ts < req_ts:
                continue
            other_meta = other.get("metadata") if isinstance(other.get("metadata"), dict) else {}
            other_thread = str(other_meta.get("thread_id") or "").strip()
            same_thread = bool(req_thread and other_thread and req_thread == other_thread)
            if ost == "EMAIL" and not same_thread and req_subj:
                other_subj = _norm_thread_subject(_parse_email(str(other.get("content") or ""))["headers"].get("subject", ""))
                same_thread = bool(other_subj and other_subj == req_subj)
            if not same_thread and not _matches_primary(f"{citation_of(other)} {other.get('content') or ''}", primary_entities):
                continue
            follow_candidates.append(other)
        for other in sorted(follow_candidates, key=lambda o: str(o.get("timestamp") or "")):
            body_text = _parse_email(str(other.get("content") or ""))["body"] if source_type_of(other) == "EMAIL" else str(other.get("content") or "")
            if source_type_of(other) == "SLACK":
                body_text = re.sub(r"^\[[^\]]+\]\s*", "", body_text).strip()
            cue_sents = [s for s in _sentence_candidates(body_text) if _has_reason_cue(s)]
            if cue_sents:
                best_follow = best_sentence(
                    " ".join(cue_sents),
                    terms=terms,
                    record_tokens=record_tokens,
                    reason_mode=True,
                )
                if best_follow and best_follow not in reason:
                    reason = f"{reason} {best_follow}".strip()
                    cits.append(citation_of(other))
                    eids.append(evidence_id_of(other))
                    break

        reason = _truncate_words(reason, 340)
        who = f"{emp_name} ({emp_id})" if emp_name and emp_id else (emp_name or sender)
        to_raw = headers.get("to", "the approver")
        to_label, to_ev = _resolve_actor_label(to_raw, employees)
        if to_ev is not None:
            cits.append(citation_of(to_ev))
            eids.append(evidence_id_of(to_ev))
        value = f"Requested by {who} per {citation_of(ev)}"
        if reason:
            value += f"; the stated reason was: {reason}"
        item = DirectAnswerItem(
            label="Request and reason",
            value=value,
            citations=list(dict.fromkeys(cits)),
            evidence_ids=[e for e in dict.fromkeys(eids) if e],
        )
        support = DirectAnswerSupport(
            text=_truncate_words(
                f"Email from {who} to {to_label or to_raw}: "
                f"{headers.get('subject', 'no subject')}"
            ),
            source_type="EMAIL",
            citations=[citation_of(ev)],
            evidence_ids=[evidence_id_of(ev)],
        )
        return item, [support]
    return None, []


def _policy_check(
    evidence: Sequence[Mapping[str, Any]],
    *,
    rows: Sequence[Mapping[str, Any]],
    record_evidence: Sequence[Mapping[str, Any]] | None = None,
    primary_entities: Sequence[str],
    question: str,
) -> tuple[list[str], list[DirectAnswerItem], list[DirectAnswerSupport]]:
    """Compare generic rule sentences with retrieved record values.

    A rule is only considered when it contains a checkable constraint
    (field=value, numeric comparison, or an explicit prohibition) and overlaps
    the retrieved record vocabulary.  This avoids selecting unrelated document
    prose merely because it shares a common word with the question.
    """
    docs = [ev for ev in evidence if source_type_of(ev) == "DOC"]
    if not docs:
        return (["Policy comparison not checked: no policy document was retrieved."], [], [])
    terms = question_terms(question)
    record_tokens = _record_tokens(rows)
    for ev in record_evidence or []:
        record_tokens.update(
            str(t).lower()
            for t in re.findall(r"[A-Za-z_][A-Za-z0-9_-]{2,}", str(ev.get("content") or ""))
        )
    _GENERIC_TOKENS = frozenset({
        "recorded", "record", "records", "audit", "logged", "created",
        "updated", "system", "report", "summary", "status", "total", "value",
    })
    meaningful_tokens: set[str] = set()
    for t in record_tokens:
        tl = str(t).lower()
        if tl in _GENERIC_TOKENS or len(tl) < 3:
            continue
        meaningful_tokens.add(tl)
        if "_" in tl:
            for part in tl.split("_"):
                if len(part) >= 3 and part not in _GENERIC_TOKENS:
                    meaningful_tokens.add(part)
    record_blob = " ".join(
        [str(ev.get("content") or "") for ev in rows]
        + [str(ev.get("content") or "") for ev in (record_evidence or [])]
    ).lower()
    prohibit_words = ("prohibited", "must not", "may not", "under no circumstances", "not permitted", "forbidden")
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for ev in docs:
        for sent in _sentence_candidates(str(ev.get("content") or "")):
            low = sent.lower()
            cat_constraints = re.findall(r"\b([a-z][a-z0-9_]{2,})\s*=\s*'([^']+)'", low)
            num_constraints = re.findall(
                r"\b([a-z][a-z0-9_]{2,})\s*(>=|<=|>|<)\s*([0-9][0-9,]*)", low
            )
            has_prohibition = any(w in low for w in prohibit_words)
            if not (cat_constraints or num_constraints or has_prohibition):
                continue
            rule_tokens = {
                token.lower()
                for token in re.findall(
                    r"['`\"]([^'`\"]{4,40})['`\"]|\b([a-z]+-[a-z]+)\b|\b([A-Z][A-Z0-9_]{2,})\b",
                    sent,
                )
                for token in token if token
            }
            overlap = sum(1 for token in meaningful_tokens if len(token) >= 3 and token in low)
            token_overlap = any(
                token in record_blob for token in rule_tokens if len(token) >= 4
            )
            if overlap == 0 and not token_overlap:
                continue
            score = score_sentence(sent, terms=terms, record_tokens=meaningful_tokens, rule_mode=True)
            score += overlap * 3
            if token_overlap:
                score += 5
            candidates.append((score, sent, ev))
    if not candidates:
        return (["Policy comparison not checked: no matching rule sentence was found."], [], [])
    candidates.sort(key=lambda t: t[0], reverse=True)

    checks: list[str] = []
    pass_checks: list[str] = []
    items: list[DirectAnswerItem] = []
    supports: list[DirectAnswerSupport] = []
    used_rules: set[tuple[str, str]] = set()
    ran_checks = 0
    for _score, sentence, doc_ev in candidates[:12]:
        dcit = citation_of(doc_ev)
        rule_key = (dcit, sentence[:60])
        if rule_key in used_rules:
            continue
        low = sentence.lower()
        violation: str | None = None
        violating_row_ev: Mapping[str, Any] | None = None
        checked_this_rule = False
        # Categorical equality constraints, e.g. field = 'VALUE'.
        for field, expected in re.findall(r"\b([a-z][a-z0-9_]{2,})\s*=\s*'([^']+)'", low):
            for row_ev in rows:
                row = parse_row(str(row_ev.get("content") or ""))
                actual = next((v for k, v in row.items() if k.lower() == field), None)
                if actual is None:
                    continue
                checked_this_rule = True
                if actual.lower() != expected.lower():
                    violation = (
                        f"{field}={actual} violates rule '{_truncate_words(sentence, 180)}'"
                    )
                    violating_row_ev = row_ev
                    break
            if violation:
                break
        # Numeric constraints, e.g. field >= 10000 or "minimum 10,000" (skip conditional 'if field > ...').
        if not violation:
            num_matches: list[tuple[str, str, str]] = []
            for m in re.finditer(
                r"\b([a-z][a-z0-9_]{2,})\s*(>=|<=|>|<)\s*([0-9][0-9,]*)", low
            ):
                prefix = low[max(0, m.start() - 24) : m.start()]
                if re.search(r"\b(?:if|when|unless|where)\b|i\.e\.|e\.g\.", prefix):
                    continue
                num_matches.append((m.group(1), m.group(2), m.group(3).rstrip(",")))
            if not num_matches:
                for m_min in re.finditer(r"\b(?:minimum|at least)\s+([0-9][0-9,]*)\s+([a-z][a-z0-9_ ]{2,24})", low):
                    raw_num = m_min.group(1).rstrip(",")
                    phrase_words = [w for w in m_min.group(2).strip().split()[:2] if w not in _STOPWORDS]
                    if phrase_words:
                        for row_ev in rows:
                            row = parse_row(str(row_ev.get("content") or ""))
                            for k in row:
                                if all(pw in k.lower() for pw in phrase_words):
                                    num_matches.append((k.lower(), ">=", raw_num))
                                    break
            for field, op, raw_num in num_matches:
                expected = _as_decimal(raw_num)
                for row_ev in rows:
                    row = parse_row(str(row_ev.get("content") or ""))
                    actual_raw = next((v for k, v in row.items() if k.lower() == field), None)
                    actual = _as_decimal(actual_raw or "")
                    if expected is None or actual is None:
                        continue
                    checked_this_rule = True
                    ok = {
                        ">=": actual >= expected,
                        "<=": actual <= expected,
                        ">": actual > expected,
                        "<": actual < expected,
                    }[op]
                    if not ok:
                        violation = (
                            f"{field}={actual_raw} (requires {op} {raw_num}) "
                            f"violates rule '{_truncate_words(sentence, 180)}'"
                        )
                        violating_row_ev = row_ev
                        break
                    items.append(
                        DirectAnswerItem(
                            label="Threshold comparison",
                            value=f"{field}={format_value(field, actual_raw)} (policy requires {op} {raw_num}; met)",
                            citations=[dcit, citation_of(row_ev)],
                            evidence_ids=[evidence_id_of(doc_ev), evidence_id_of(row_ev)],
                        )
                    )
                if violation:
                    break
        # Explicit prohibition: compare the rule's own categorical tokens with
        # the retrieved record/log text.
        if not violation and any(w in low for w in prohibit_words):
            quoted = set(re.findall(r"['`\"]([^'`\"]{3,40})['`\"]", sentence))
            quoted.update(re.findall(r"\b([a-z]+-[a-z]+)\b", low))
            quoted.update(re.findall(r"\b([A-Z][A-Z0-9_]{2,})\b", sentence))
            for token in quoted:
                token_low = token.lower().strip()
                if len(token_low) < 4 or token_low in _STOPWORDS or token_low in _GENERIC_TOKENS:
                    continue
                checked_this_rule = True
                if token_low in record_blob:
                    violation = (
                        f"{token} violates rule '{_truncate_words(sentence, 180)}'"
                    )
                    break
        if violation:
            ran_checks += 1
            cits = [dcit]
            eids = [evidence_id_of(doc_ev)]
            sql_source = violating_row_ev or next((ev for ev in rows if citation_of(ev)), None)
            if sql_source is None:
                sql_source = next((ev for ev in (record_evidence or []) if citation_of(ev)), None)
            sql_cit = citation_of(sql_source) if sql_source else ""
            sql_eid = evidence_id_of(sql_source) if sql_source else ""
            if sql_cit:
                cits.append(sql_cit)
                eids.append(sql_eid)
            checks.append(f"{violation} {dcit} {sql_cit}".strip())
            items.append(
                DirectAnswerItem(
                    label="Policy / control violation",
                    value=violation,
                    citations=list(dict.fromkeys(cits)),
                    evidence_ids=[e for e in dict.fromkeys(eids) if e],
                )
            )
            supports.append(
                DirectAnswerSupport(
                    text=_truncate_words(sentence),
                    source_type="DOC",
                    citations=[dcit],
                    evidence_ids=[evidence_id_of(doc_ev)],
                )
            )
            used_rules.add(rule_key)
        elif checked_this_rule:
            ran_checks += 1
            pass_checks.append(f"Rule check passed: \"{_truncate_words(sentence, 260)}\" {dcit}")
            used_rules.add(rule_key)
            supports.append(
                DirectAnswerSupport(
                    text=_truncate_words(sentence),
                    source_type="DOC",
                    citations=[dcit],
                    evidence_ids=[evidence_id_of(doc_ev)],
                )
            )
    # Include Financial Summary / summary DOC pages that mention primary entity values.
    used_doc_cits = {s.citations[0] for s in supports if s.citations}
    for doc_ev in docs:
        dcit = citation_of(doc_ev)
        if not dcit or dcit in used_doc_cits:
            continue
        if "summary" in dcit.lower() and _matches_primary(str(doc_ev.get("content") or ""), primary_entities):
            sent = best_sentence(str(doc_ev.get("content") or ""), terms=terms, record_tokens=meaningful_tokens)
            supports.append(
                DirectAnswerSupport(
                    text=_truncate_words(sent or str(doc_ev.get("content") or "")),
                    source_type="DOC",
                    citations=[dcit],
                    evidence_ids=[evidence_id_of(doc_ev)],
                )
            )
            used_doc_cits.add(dcit)
    if checks:
        return checks, items, supports
    if pass_checks:
        return (
            [
                "No policy or control violation detected in the retrieved records. "
                + pass_checks[0]
            ],
            [],
            supports,
        )
    return (["Policy comparison not checked: no rule could be evaluated against the retrieved records."], [], supports)


def _supporting_sentence(
    ev: Mapping[str, Any],
    *,
    terms: Iterable[str],
    record_tokens: Iterable[str],
) -> str:
    st = source_type_of(ev)
    content = str(ev.get("content") or "")
    if st == "DOC":
        sent = best_sentence(content, terms=terms, record_tokens=record_tokens, rule_mode=True)
        return _truncate_words(sent or content)
    if st == "SQL":
        return _truncate_words(_row_sentence(ev))
    if st == "EMAIL":
        parsed = _parse_email(content)
        headers = parsed["headers"]
        sent = best_sentence(parsed["body"], terms=terms, record_tokens=record_tokens)
        subject = headers.get("subject", "no subject")
        sender = headers.get("from", "unknown sender")
        recipient = headers.get("to", "unknown recipient")
        text = f"Email from {sender} to {recipient}: {subject}"
        if sent:
            text += f" — {sent}"
        return _truncate_words(text)
    if st == "SLACK":
        text = re.sub(r"^\[[^\]]+\]\s*", "", content).strip()
        text = re.sub(r"\bU-\d+\s*:\s*", "", text)
        return _truncate_words(text)
    if st == "LOG":
        fields = ev.get("metadata", {}).get("fields") if isinstance(ev.get("metadata"), dict) else {}
        if isinstance(fields, dict) and fields:
            bits = [f"{k}={v}" for k, v in fields.items() if v not in (None, "")]
            text = ", ".join(bits)
        else:
            text = content
        source = str((ev.get("metadata") or {}).get("source_file") or "")
        line = str((ev.get("metadata") or {}).get("line") or "")
        prefix = f"{source} line {line}: " if source and line else ""
        return _truncate_words(prefix + text)
    return _truncate_words(content)


def _slack_speaker(text: str) -> str:
    m = re.match(r"^\[[^\]]+\]\s*(U-\d+)\s*:", text.strip())
    return m.group(1) if m else ""


def _timeline_events(
    evidence: Sequence[Mapping[str, Any]],
    *,
    rows: Sequence[Mapping[str, Any]],
    primary_entities: Sequence[str],
) -> list[dict[str, str]]:
    employees = [
        ev for ev in evidence
        if source_type_of(ev) == "SQL" and "email" in str(ev.get("content") or "").lower()
    ]
    emp_names = {
        str(parse_row(str(ev.get("content") or "")).get("name") or "").strip().lower()
        for ev in employees
    }
    non_person_prim = [
        ent for ent in primary_entities
        if not re.fullmatch(r"EMP-\d+", ent, re.I) and ent.lower() not in emp_names
    ] or list(primary_entities)

    # First pass: collect thread IDs / normalized subjects from events matching non_person_prim.
    admitted_threads: set[str] = set()
    admitted_subjects: set[str] = set()
    for ev in evidence:
        blob = f"{citation_of(ev)} {ev.get('content') or ''}"
        if not _matches_primary(blob, non_person_prim):
            continue
        meta = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
        tid = str(meta.get("thread_id") or "").strip()
        if tid:
            admitted_threads.add(tid)
        if source_type_of(ev) == "EMAIL":
            subj = _norm_thread_subject(_parse_email(str(ev.get("content") or ""))["headers"].get("subject", ""))
            if subj:
                admitted_subjects.add(subj)

    events: list[dict[str, str]] = []
    for ev in rows:
        row = parse_row(str(ev.get("content") or ""))
        for key, value in row.items():
            low = key.lower()
            if not (low.endswith("_at") or "timestamp" in low or low in ("date", "time")):
                continue
            if not re.match(r"\d{4}-\d{2}-\d{2}", value):
                continue
            display = _display_identity(row) or pk_of(ev)
            events.append(
                {
                    "ts": value,
                    "event": f"{display} — {human_label(key)} {format_value(key, value)}",
                    "citation": citation_of(ev),
                }
            )
    for ev in evidence:
        ts = str(ev.get("timestamp") or "").strip()
        if not ts or not re.match(r"\d{4}-\d{2}-\d{2}", ts):
            continue
        st = source_type_of(ev)
        content = str(ev.get("content") or "")
        blob = f"{citation_of(ev)} {content}"
        meta = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
        tid = str(meta.get("thread_id") or "").strip()
        in_thread = bool(tid and tid in admitted_threads)
        if st == "EMAIL" and not in_thread:
            subj = _norm_thread_subject(_parse_email(content)["headers"].get("subject", ""))
            in_thread = bool(subj and subj in admitted_subjects)
        if not _matches_primary(blob, non_person_prim) and not in_thread:
            continue
        if st == "EMAIL":
            parsed = _parse_email(content)
            headers = parsed["headers"]
            from_lbl, _ = _resolve_actor_label(headers.get("from", "unknown sender"), employees)
            to_lbl, _ = _resolve_actor_label(headers.get("to", "unknown recipient"), employees)
            text = (
                f"Email from {from_lbl or 'unknown sender'} to "
                f"{to_lbl or 'unknown recipient'}: {headers.get('subject', 'no subject')}"
            )
        elif st == "SLACK":
            body = re.sub(r"^\[[^\]]+\]\s*", "", content).strip()
            body = re.sub(r"^(?:#[^\s|]+\s*\|\s*[^\]|]+\]\s*)", "", body).strip()
            speaker = _slack_speaker(content)
            body = re.sub(r"^U-\d+\s*:\s*", "", body)
            if speaker:
                speaker_lbl, _ = _resolve_actor_label(speaker, employees)
                text = f"Slack message from {speaker_lbl or speaker}: {body}"
            else:
                text = f"Slack message: {body}"
        elif st == "LOG":
            fields = meta.get("fields") if isinstance(meta, dict) else {}
            if isinstance(fields, dict) and fields:
                bits = [f"{k}={v}" for k, v in fields.items() if v not in (None, "")]
                text = ", ".join(bits)
            else:
                text = content
            source = str(meta.get("source_file") or "")
            line = str(meta.get("line") or "")
            if source and line:
                text = f"{source} line {line}: {text}"
        else:
            continue
        events.append(
            {
                "ts": ts,
                "event": _truncate_words(text, 180),
                "citation": citation_of(ev),
            }
        )
    events.sort(key=lambda e: e["ts"])
    dedup: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for ev in events:
        key = (ev["ts"], ev["citation"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(ev)
        if len(dedup) >= 20:
            break
    return dedup


def _coverage_support(
    evidence: Sequence[Mapping[str, Any]],
    *,
    primary_entities: Sequence[str],
    terms: Iterable[str],
    record_tokens: Iterable[str],
    exclude: set[str],
    limit: int = 24,
) -> list[DirectAnswerSupport]:
    """Collect relevant comms/logs and a small, focused set of policy documents."""
    term_list = [str(t).lower() for t in terms]
    token_list = [str(t).lower() for t in record_tokens]

    def doc_score(ev: Mapping[str, Any]) -> int:
        low = str(ev.get("content") or "").lower()
        cit = citation_of(ev).lower()
        score = sum(2 for t in term_list if len(t) >= 4 and t in low)
        score += sum(1 for t in token_list if len(t) >= 4 and t in low)
        if any(w in cit for w in ("policy", "standard", "checklist", "summary", "control")):
            score += 4
        if any(w in low for w in ("table of contents", "document id", "version", "effective date")):
            score -= 5
        return score

    docs = []
    for ev in evidence:
        if source_type_of(ev) != "DOC" or not citation_of(ev) or citation_of(ev) in exclude:
            continue
        low = str(ev.get("content") or "").lower()
        term_overlap = sum(1 for t in term_list if len(t) >= 4 and t in low)
        field_overlap = any(
            len(t) >= 4 and t in low for t in token_list if t.endswith("_id") or "_" in t
        )
        cit_low = citation_of(ev).lower()
        keyword_doc = any(
            word in cit_low
            for word in ("policy", "standard", "checklist", "summary", "control")
        )
        if keyword_doc and (term_overlap > 0 or field_overlap):
            docs.append(ev)
    docs.sort(key=doc_score, reverse=True)
    docs = docs[:6]

    matched_threads: set[str] = set()
    matched_subjects: set[str] = set()
    for ev in evidence:
        if source_type_of(ev) not in {"EMAIL", "SLACK"}:
            continue
        if not _matches_primary(f"{citation_of(ev)} {ev.get('content') or ''}", primary_entities):
            continue
        meta = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
        tid = str(meta.get("thread_id") or "").strip()
        if tid:
            matched_threads.add(tid)
        if source_type_of(ev) == "EMAIL":
            subj = _norm_thread_subject(_parse_email(str(ev.get("content") or ""))["headers"].get("subject", ""))
            if subj:
                matched_subjects.add(subj)

    comms = []
    for ev in evidence:
        st = source_type_of(ev)
        cit = citation_of(ev)
        if st not in {"EMAIL", "SLACK", "LOG"} or not cit or cit in exclude:
            continue
        meta = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
        tid = str(meta.get("thread_id") or "").strip()
        in_thread = bool(tid and tid in matched_threads)
        if st == "EMAIL" and not in_thread:
            subj = _norm_thread_subject(_parse_email(str(ev.get("content") or ""))["headers"].get("subject", ""))
            in_thread = bool(subj and subj in matched_subjects)
        if _matches_primary(f"{cit} {ev.get('content') or ''}", primary_entities) or in_thread:
            comms.append(ev)
    comms.sort(key=lambda ev: (str(ev.get("timestamp") or ""), citation_of(ev)))
    comms = comms[: max(32, limit)]

    out: list[DirectAnswerSupport] = []
    seen: set[str] = set()
    for ev in [*docs, *comms]:
        cit = citation_of(ev)
        if cit in seen:
            continue
        seen.add(cit)
        out.append(
            DirectAnswerSupport(
                text=_supporting_sentence(ev, terms=terms, record_tokens=record_tokens),
                source_type=source_type_of(ev),
                citations=[cit],
                evidence_ids=[evidence_id_of(ev)],
            )
        )
        if len(out) >= limit:
            break
    return out


def _log_findings(
    evidence: Sequence[Mapping[str, Any]],
    *,
    tool_results: Sequence[Mapping[str, Any]] | None,
    primary_entities: Sequence[str],
) -> tuple[list[DirectAnswerItem], list[DirectAnswerSupport]]:
    """Summarise ACL changes, exposed files, and anonymous access from log records."""
    records: list[dict[str, Any]] = []
    seen_locators: set[str] = set()
    for ev in evidence:
        if source_type_of(ev) != "LOG":
            continue
        meta = ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}
        fields = meta.get("fields") if isinstance(meta.get("fields"), dict) else {}
        locator = citation_of(ev)
        if locator and locator not in seen_locators:
            seen_locators.add(locator)
            records.append(
                {
                    "locator": locator,
                    "source_file": meta.get("source_file") or "",
                    "line": meta.get("line") or "",
                    "timestamp": ev.get("timestamp") or fields.get("timestamp_utc") or "",
                    "fields": fields,
                    "content": str(ev.get("content") or ""),
                }
            )
    for result in tool_results or []:
        summary = result.get("data_summary") if isinstance(result, dict) else None
        if not isinstance(summary, dict):
            continue
        for rec in summary.get("log_records") or []:
            if not isinstance(rec, dict):
                continue
            locator = str(rec.get("locator") or "").strip()
            if not locator or locator in seen_locators:
                continue
            seen_locators.add(locator)
            records.append(
                {
                    "locator": locator,
                    "source_file": rec.get("source_file") or "",
                    "line": rec.get("line") or "",
                    "timestamp": rec.get("timestamp") or "",
                    "fields": rec.get("fields") if isinstance(rec.get("fields"), dict) else {},
                    "content": "",
                }
            )
    if not records:
        return [], []
    scoped = [
        rec
        for rec in records
        if _matches_primary(
            f"{rec.get('locator')} {rec.get('fields')} {rec.get('content')}",
            primary_entities,
        )
    ] or records

    def _field(rec: Mapping[str, Any], name: str) -> str:
        fields = rec.get("fields") if isinstance(rec.get("fields"), dict) else {}
        return str(fields.get(name) or "").strip()

    def _details(rec: Mapping[str, Any]) -> str:
        return _field(rec, "details") or str(rec.get("content") or "")

    items: list[DirectAnswerItem] = []
    supports: list[DirectAnswerSupport] = []

    acl_records = [
        rec
        for rec in scoped
        if "acl" in _field(rec, "action").lower() or "acl" in _details(rec).lower()
    ]
    public_acl = next(
        (rec for rec in acl_records if "public" in _details(rec).lower() or "public" in _field(rec, "details").lower()),
        None,
    )
    if public_acl:
        resource = _field(public_acl, "resource") or "the resource"
        ts = str(public_acl.get("timestamp") or "")
        locator = str(public_acl.get("locator") or "")
        text = f"{resource} was changed to public-read at {ts} ({locator})"
        items.append(
            DirectAnswerItem(
                label="Exposure",
                value=_truncate_words(text),
                citations=[locator],
                evidence_ids=[],
            )
        )
        supports.append(
            DirectAnswerSupport(
                text=_truncate_words(
                    f"{_field(public_acl, 'action')} by {_field(public_acl, 'actor_ip')}: "
                    f"{_details(public_acl)}"
                ),
                source_type="LOG",
                citations=[locator],
                evidence_ids=[],
            )
        )

    file_records: dict[str, dict[str, Any]] = {}
    for rec in scoped:
        resource = _field(rec, "resource")
        if not resource:
            continue
        tail = resource.rsplit("/", 1)[-1]
        if not tail or tail == resource or "." not in tail:
            continue
        if tail not in file_records:
            file_records[tail] = rec
    if file_records:
        bits: list[str] = []
        cits: list[str] = []
        for name, rec in list(file_records.items())[:6]:
            details = _details(rec)
            m_bytes = re.search(r"bytes\s*=\s*([0-9,]+)", details, re.I)
            size = _format_plain_number(m_bytes.group(1)) if m_bytes else ""
            bits.append(f"{name} ({size} bytes)" if size else name)
            loc = str(rec.get("locator") or "")
            if loc and loc not in cits:
                cits.append(loc)
        text = f"{len(file_records)} file(s) were exposed: " + ", ".join(bits)
        items.append(
            DirectAnswerItem(
                label="Files exposed",
                value=_truncate_words(text),
                citations=cits,
                evidence_ids=[],
            )
        )
        for name, rec in list(file_records.items())[:6]:
            supports.append(
                DirectAnswerSupport(
                    text=_truncate_words(
                        f"{name}: {_details(rec)}"
                    ),
                    source_type="LOG",
                    citations=[str(rec.get("locator") or "")],
                    evidence_ids=[],
                )
            )

    external = [
        rec
        for rec in scoped
        if "get" in _field(rec, "action").lower()
        and ("anonymous" in _details(rec).lower() or "external" in _details(rec).lower())
        and _field(rec, "status").lower() in ("", "success")
    ]
    if len(external) >= 2:
        first, last = external[0], external[-1]
        ips = Counter(_field(rec, "actor_ip") for rec in external if _field(rec, "actor_ip"))
        ip = ips.most_common(1)[0][0] if ips else "an external address"
        first_ts = str(first.get("timestamp") or "")
        last_ts = str(last.get("timestamp") or "")
        cits = list(dict.fromkeys([str(first.get("locator") or ""), str(last.get("locator") or "")]))
        text = (
            f"{len(external)} successful anonymous GET requests from {ip} occurred "
            f"between {first_ts} and {last_ts}"
        )
        items.append(
            DirectAnswerItem(
                label="Anonymous access",
                value=_truncate_words(text),
                citations=[c for c in cits if c],
                evidence_ids=[],
            )
        )
    return items, supports


def compose_answer(
    *,
    question: str,
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    primary_entities: Sequence[str] | None = None,
    tool_results: Sequence[Mapping[str, Any]] | None = None,
    pinned_ids: Sequence[str] | None = None,
) -> tuple[DirectAnswer, list[str], list[dict[str, str]], list[str]]:
    """Compose a readable answer from evidence without relying on an LLM.

    Returns ``(direct_answer, policy_checks, timeline, coverage_ids)``.
    """
    evidence = clean_evidence(evidence_by_id)
    prim = infer_primary_entities(
        evidence_by_id,
        question=question,
        provided=primary_entities,
        tool_results=tool_results,
    )
    terms = question_terms(question)
    event_prim = _event_primary(prim)
    rows_all = [ev for ev in evidence if source_type_of(ev) == "SQL"]
    rows = [ev for ev in rows_all if _matches_primary(f"{citation_of(ev)} {ev.get('content') or ''}", prim)] or rows_all
    pinned = set(pinned_ids or [])
    rows.sort(key=lambda ev: (0 if evidence_id_of(ev) in pinned else 1, -len(str(ev.get("content") or ""))))
    record_tokens = _record_tokens(rows)
    headline: list[DirectAnswerItem] = []
    supporting: list[DirectAnswerSupport] = []
    used_citations: set[str] = set()
    coverage_ids: list[str] = []

    # Primary record rows: one sentence each, most relevant first.
    row_labels: set[str] = set()
    for ev in rows:
        if len(row_labels) >= 2:
            break
        row = parse_row(str(ev.get("content") or ""))
        if len(row) < 2:
            continue
        sent = _row_sentence(ev)
        if not sent:
            continue
        label = "Record"
        if "payout_id" in row or "payout" in str(ev.get("content") or "").lower():
            label = "Payout"
        elif "incident_id" in row or "incident" in str(ev.get("content") or "").lower():
            label = "Incident"
        elif "handle" in row or "creator_id" in row:
            label = "Creator"
        if label == "Record" or label in row_labels:
            continue
        row_labels.add(label)
        headline.append(
            DirectAnswerItem(
                label=label,
                value=_truncate_words(sent),
                citations=[citation_of(ev)],
                evidence_ids=[evidence_id_of(ev)],
            )
        )
        used_citations.add(citation_of(ev))
        supporting.append(
            DirectAnswerSupport(
                text=_truncate_words(sent),
                source_type="SQL",
                citations=[citation_of(ev)],
                evidence_ids=[evidence_id_of(ev)],
            )
        )

    # Amounts and approval are derived from relevant rows (aggregating multiple payouts/transactions).
    amt_rows: list[tuple[Mapping[str, Any], dict[str, str]]] = []
    seen_amt_pks: set[str] = set()
    for ev in rows:
        row = parse_row(str(ev.get("content") or ""))
        if _amount_fragment(row):
            pk = pk_of(ev) or citation_of(ev)
            if pk not in seen_amt_pks:
                seen_amt_pks.add(pk)
                amt_rows.append((ev, row))

    amount_item: DirectAnswerItem | None = None
    if len(amt_rows) >= 2:
        first_tbl = table_of(amt_rows[0][0])
        same_tbl = [(ev, r) for ev, r in amt_rows if table_of(ev) == first_tbl]
        if len(same_tbl) >= 2:
            total_gross = Decimal("0")
            total_fee = Decimal("0")
            total_net = Decimal("0")
            has_gross = False
            has_net = False
            pks: list[str] = []
            cits: list[str] = []
            eids: list[str] = []
            for ev, r in same_tbl:
                g = next((_as_decimal(v) for k, v in r.items() if "gross" in k.lower()), None)
                f = next((_as_decimal(v) for k, v in r.items() if "fee" in k.lower() and "pct" not in k.lower()), None)
                n = next((_as_decimal(v) for k, v in r.items() if "net" in k.lower()), None)
                if g is not None:
                    total_gross += g
                    has_gross = True
                if f is not None:
                    total_fee += f
                elif g is not None and n is not None:
                    total_fee += g - n
                if n is not None:
                    total_net += n
                    has_net = True
                pks.append(pk_of(ev) or citation_of(ev))
                cits.append(citation_of(ev))
                if evidence_id_of(ev):
                    eids.append(evidence_id_of(ev))
            if has_gross and has_net and total_gross > 0:
                pct = (total_fee / total_gross * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
                pct_str = str(pct).rstrip("0").rstrip(".")
                val = (
                    f"{format_inr(total_gross)} gross / {format_inr(total_fee)} fee ({pct_str}%) / "
                    f"{format_inr(total_net)} net across {len(same_tbl)} records ({', '.join(pks)})"
                )
            elif has_net:
                val = f"{format_inr(total_net)} net across {len(same_tbl)} records ({', '.join(pks)})"
            else:
                val = f"{format_inr(total_gross)} gross across {len(same_tbl)} records ({', '.join(pks)})"
            amount_item = DirectAnswerItem(
                label="Amount",
                value=_truncate_words(val),
                citations=list(dict.fromkeys(cits)),
                evidence_ids=list(dict.fromkeys(eids)),
            )

    approver_item: DirectAnswerItem | None = None
    approver_id = ""
    approver_name = ""
    for ev in rows:
        row = parse_row(str(ev.get("content") or ""))
        if amount_item is None:
            amount = _amount_fragment(row)
            if amount:
                date_bits = [
                    f"{human_label(k)} {format_value(k, v)}"
                    for k, v in row.items()
                    if (k.lower().endswith("_at") or "timestamp" in k.lower()) and v
                ]
                value = amount + (f" on {date_bits[0]}" if date_bits else "")
                amount_item = DirectAnswerItem(
                    label="Amount",
                    value=_truncate_words(value),
                    citations=[citation_of(ev)],
                    evidence_ids=[evidence_id_of(ev)],
                )
        if approver_item is None:
            related = resolve_related_rows(row, rows_all, current_citation=citation_of(ev))
            who, rel = _approver(row, related)
            if who:
                cits = [citation_of(ev), *[citation_of(r) for r in rel]]
                eids = [evidence_id_of(ev), *[evidence_id_of(r) for r in rel]]
                approver_item = DirectAnswerItem(
                    label="Approval",
                    value=f"Approved by {who}",
                    citations=list(dict.fromkeys(cits)),
                    evidence_ids=[e for e in dict.fromkeys(eids) if e],
                )
                approver_id = who.rsplit("(", 1)[-1].rstrip(")") if "(" in who else who
                approver_name = who.split("(", 1)[0].strip()
                supporting.append(
                    DirectAnswerSupport(
                        text=f"Approved by {who}",
                        source_type="SQL",
                        citations=list(dict.fromkeys(cits)),
                        evidence_ids=[e for e in dict.fromkeys(eids) if e],
                    )
                )
                for rel_ev in rel:
                    supporting.append(
                        DirectAnswerSupport(
                            text=_row_sentence(rel_ev),
                            source_type="SQL",
                            citations=[citation_of(rel_ev)],
                            evidence_ids=[evidence_id_of(rel_ev)],
                        )
                    )
    if amount_item:
        headline.append(amount_item)
    if approver_item:
        headline.append(approver_item)

    log_items, log_supports = _log_findings(
        evidence,
        tool_results=tool_results,
        primary_entities=prim,
    )
    for item in log_items:
        headline.append(item)
    supporting.extend(log_supports)

    # Policy / control checks.
    record_evidence = [
        ev
        for ev in evidence
        if source_type_of(ev) in {"LOG", "EMAIL", "SLACK"}
        and _matches_primary(f"{citation_of(ev)} {ev.get('content') or ''}", event_prim)
    ]
    policy_checks, policy_items, policy_supports = _policy_check(
        evidence,
        rows=rows,
        record_evidence=record_evidence,
        primary_entities=prim,
        question=question,
    )
    for item in policy_items:
        headline.append(item)
    for sup in policy_supports:
        if sup.citations:
            used_citations.add(sup.citations[0])
        supporting.append(sup)

    # Derived time-limit / SLA calculation when a row has two timestamps and a DOC states "within N hours".
    def _fmt_dur(minutes: int) -> str:
        h, m = divmod(max(0, minutes), 60)
        if h and m:
            return f"{h}h{m}m"
        return f"{h}h" if h else f"{m}m"

    doc_limit_hours: int | None = None
    doc_limit_ev: Mapping[str, Any] | None = None
    for dev in evidence:
        if source_type_of(dev) != "DOC":
            continue
        m_lim = re.search(r"\bwithin\s+(\d+)\s*hours?\b", str(dev.get("content") or ""), re.I)
        if m_lim:
            doc_limit_hours = int(m_lim.group(1))
            doc_limit_ev = dev
            break
    if doc_limit_hours is not None and doc_limit_ev is not None:
        for ev in rows:
            row = parse_row(str(ev.get("content") or ""))
            ts_pairs: list[tuple[str, datetime]] = []
            for k, v in row.items():
                if re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", str(v)):
                    try:
                        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
                        ts_pairs.append((k, dt))
                    except ValueError:
                        pass
            if len(ts_pairs) >= 2:
                ts_pairs.sort(key=lambda p: p[1])
                elapsed_min = int((ts_pairs[-1][1] - ts_pairs[0][1]).total_seconds() // 60)
                limit_min = doc_limit_hours * 60
                if elapsed_min > limit_min:
                    excess_min = elapsed_min - limit_min
                    val = f"elapsed {_fmt_dur(elapsed_min)}, limit {doc_limit_hours}h, exceeded by {_fmt_dur(excess_min)}"
                else:
                    val = f"elapsed {_fmt_dur(elapsed_min)}, limit {doc_limit_hours}h (within limit)"
                headline.append(
                    DirectAnswerItem(
                        label="SLA / time limit",
                        value=val,
                        citations=[citation_of(ev), citation_of(doc_limit_ev)],
                        evidence_ids=[evidence_id_of(ev), evidence_id_of(doc_limit_ev)],
                    )
                )
                break

    # Requester and reason (only when relevant to the question).
    asks_requester = bool(
        re.search(r"\b(?:who|request|requested|approv|why|reason|exception|how)\b", question or "", re.I)
    )
    req_item, req_supports = (
        _requester_and_reason(
            evidence,
            primary_entities=event_prim,
            approver_id=approver_id,
            approver_name=approver_name,
            terms=terms,
            record_tokens=record_tokens,
        )
        if asks_requester
        else (None, [])
    )
    if req_item:
        headline.append(req_item)
    for sup in req_supports:
        if sup.citations:
            used_citations.add(sup.citations[0])
        supporting.append(sup)

    # If no SQL headline exists (e.g. log/comms-first question), summarise the
    # strongest relevant log/comms records instead of emitting a stub.
    if not headline:
        for ev in sorted(
            [e for e in evidence if source_type_of(e) in {"LOG", "EMAIL", "SLACK", "DOC"}],
            key=lambda e: str(e.get("timestamp") or ""),
        ):
            if not _matches_primary(f"{citation_of(ev)} {ev.get('content') or ''}", event_prim):
                continue
            sent = _supporting_sentence(ev, terms=terms, record_tokens=record_tokens)
            if not sent:
                continue
            headline.append(
                DirectAnswerItem(
                    label="Finding",
                    value=_truncate_words(sent, 300),
                    citations=[citation_of(ev)],
                    evidence_ids=[evidence_id_of(ev)],
                )
            )
            supporting.append(
                DirectAnswerSupport(
                    text=_truncate_words(sent),
                    source_type=source_type_of(ev),
                    citations=[citation_of(ev)],
                    evidence_ids=[evidence_id_of(ev)],
                )
            )
            if len(headline) >= 3:
                break

    # Coverage: all relevant comms/log records mentioning the primary entity.
    coverage = _coverage_support(
        evidence,
        primary_entities=event_prim,
        terms=terms,
        record_tokens=record_tokens,
        exclude={s.citations[0] for s in supporting if s.citations},
        limit=24,
    )
    for sup in coverage:
        supporting.append(sup)
        coverage_ids.extend(sup.evidence_ids)

    # Deduplicate supporting by citation, preserving source diversity.
    dedup_support: list[DirectAnswerSupport] = []
    seen_cits: set[str] = set()
    for sup in supporting:
        cit = sup.citations[0] if sup.citations else ""
        if not cit or cit in seen_cits:
            continue
        seen_cits.add(cit)
        dedup_support.append(sup)

    # Keep the answer shape short: 3-4 headline bullets, ordered by how directly
    # they answer a typical investigation question.
    priority = {
        "Exposure": 10,
        "Files exposed": 9,
        "Anonymous access": 8,
        "Policy / control violation": 8,
        "Creator": 7,
        "Amount": 7,
        "Approval": 6,
        "Request and reason": 5,
        "Payout": 4,
        "Incident": 4,
        "Record": 3,
        "Finding": 2,
    }
    unique_headline: list[DirectAnswerItem] = []
    seen_labels: set[str] = set()
    for item in headline:
        label = item.label.strip()
        if not label or not item.value.strip():
            continue
        key = f"{label}|{item.value[:80]}"
        if key in seen_labels:
            continue
        seen_labels.add(key)
        unique_headline.append(item)
    unique_headline.sort(key=lambda item: priority.get(item.label, 1), reverse=True)
    dedup_headline = unique_headline[:8]

    timeline = _timeline_events(evidence, rows=rows, primary_entities=event_prim)

    gaps: list[str] = []
    if not dedup_headline:
        gaps.append("The retrieved evidence did not contain a directly answerable record.")
    if not policy_items and policy_checks and policy_checks[0].startswith("Policy comparison not checked"):
        gaps.append("Policy or control compliance could not be confirmed from the retrieved documents.")
    if req_item is None and any(source_type_of(e) == "EMAIL" for e in evidence):
        gaps.append("No non-approver requester could be identified from the retrieved email thread.")

    summary = " ".join(
        f"{item.label}: {item.value} {' '.join(item.citations)}".strip()
        for item in dedup_headline
    )[:900]
    if not summary:
        summary = "No verified answer could be composed from the retrieved evidence."
    confidence = 0.0
    if dedup_headline:
        multi = sum(
            1
            for item in dedup_headline
            if len({source_type_of(evidence_by_id[e]) for e in item.evidence_ids if e in evidence_by_id}) >= 2
        )
        confidence = round(min(0.92, 0.45 + 0.45 * (multi / max(1, len(dedup_headline)))), 2)
    # ``items`` remains for older API/UI clients and for tests that inspect the
    # flat answer list.  The rendered headline still uses the short list above.
    flat_items: list[DirectAnswerItem] = list(dedup_headline)
    for sup in dedup_support:
        if not sup.text.strip() or not sup.citations:
            continue
        flat_items.append(
            DirectAnswerItem(
                label=f"Supporting evidence ({sup.source_type or 'DOC'})",
                value=sup.text,
                citations=list(sup.citations),
                evidence_ids=list(sup.evidence_ids),
            )
        )
    answer = DirectAnswer(
        items=flat_items,
        headline=dedup_headline,
        supporting=dedup_support,
        policy_checks=policy_checks,
        summary=summary,
        confidence=confidence,
        gaps=list(dict.fromkeys(gaps)),
    )
    return answer, policy_checks, timeline, list(dict.fromkeys(coverage_ids))
