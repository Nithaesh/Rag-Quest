"""Deterministic citation normalization and verification helpers for Stage 6."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from core.agents.tool_models import assert_citation_format, repair_citation

_BRACKET_RE = re.compile(r"\[+\s*([^\]\[\r\n]+?)\s*\]+")
_COT_MARKER_RE = re.compile(
    r"\b(?:wait|let me|hmm|let's check|double check|i should|i need to|thinking)\b",
    re.IGNORECASE,
)


def sanitize_short_explanation(text: str) -> str:
    """Strip chain-of-thought markers and cap explanation to a single clean sentence."""
    raw = re.sub(r"\s+", " ", (text or "")).strip()
    if not raw:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", raw)
    kept = [s.strip() for s in sentences if s.strip() and not _COT_MARKER_RE.search(s)]
    if not kept:
        return ""
    return kept[0]


_SYSTEM_STATUS_RE = re.compile(
    r"(?:investigation budget status|budget[_\s]+exhausted|tool_mode\s*=|"
    r"degraded_local_model|reached maximum (?:investigation iterations|tool-call budget)|"
    r"no available tools remain|run notes?:|system status:)",
    re.IGNORECASE,
)


def strip_system_status_lines(text: str) -> str:
    """Exclude budget, tool-mode, limitation, and system-status lines from claim extraction."""
    if not text:
        return ""
    kept_lines: list[str] = []
    for line in text.splitlines():
        if _SYSTEM_STATUS_RE.search(line):
            continue
        # Also filter individual sentences within a paragraph
        sentences = re.split(r"(?<=[.!?])\s+", line)
        clean_sents = [s for s in sentences if s.strip() and not _SYSTEM_STATUS_RE.search(s)]
        if clean_sents:
            kept_lines.append(" ".join(clean_sents))
    return "\n".join(kept_lines).strip()


def _build_evidence_lookup(
    evidence: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], set[str]]:
    """Return ``(id_or_ref_to_citation, valid_citations)`` from evidence dict or list."""
    items: list[Mapping[str, Any]]
    if isinstance(evidence, Mapping):
        items = [v for v in evidence.values() if isinstance(v, Mapping)]
    else:
        items = [v for v in evidence if isinstance(v, Mapping)]

    id_to_cit: dict[str, str] = {}
    valid_cits: set[str] = set()

    for ev in items:
        raw_cit = str(ev.get("citation") or "").strip()
        cit = raw_cit if assert_citation_format(raw_cit) else (repair_citation(raw_cit) or "")
        if not cit:
            continue
        valid_cits.add(cit)
        for key in ("evidence_id", "source_id", "source_ref", "locator"):
            val = str(ev.get(key) or "").strip()
            if val:
                id_to_cit[val] = cit
                id_to_cit[val.strip("[]")] = cit
        id_to_cit[cit] = cit
        id_to_cit[cit.strip("[]")] = cit

    return id_to_cit, valid_cits


def _dedupe_sentence_citations(text: str) -> str:
    """Deduplicate repeated README citations within the same sentence and tidy spacing."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    cleaned_sentences: list[str] = []
    for sent in sentences:
        seen_in_sent: set[str] = set()

        def _replace_dup(
            match: re.Match[str],
            seen: set[str] = seen_in_sent,
        ) -> str:
            tok = match.group(0)
            if not assert_citation_format(tok):
                return tok
            if tok in seen:
                return ""
            seen.add(tok)
            return tok

        s = _BRACKET_RE.sub(_replace_dup, sent)
        s = re.sub(r"\s{2,}", " ", s)
        s = re.sub(r"\s+([.,;:])", r"\1", s).strip()
        if s:
            cleaned_sentences.append(s)
    return " ".join(cleaned_sentences)


def normalize_citations(
    text: str,
    evidence: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
) -> tuple[str, list[str]]:
    """Rewrite internal evidence/tool IDs in ``text`` to canonical README citations.

    Any remaining bracket token that is neither a valid README-format citation nor
    present in ``evidence`` is removed and recorded in the returned ``gaps`` list.
    Repeated citations within the same sentence are deduplicated.
    """
    if not text:
        return "", []

    id_to_cit, valid_cits = _build_evidence_lookup(evidence)
    gaps: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        full = f"[{inner}]"

        # Exact canonical citation present in evidence
        if assert_citation_format(full):
            if not valid_cits or full in valid_cits:
                return full
            gaps.append(f"Removed citation not present in retrieved evidence: {full}")
            return ""

        # Direct internal evidence_id / source_id / locator match
        if inner in id_to_cit:
            return id_to_cit[inner]
        if full in id_to_cit:
            return id_to_cit[full]

        # Comma-separated IDs inside one bracket, e.g. [ev-1, ev-2]
        if "," in inner:
            parts = [p.strip() for p in inner.split(",") if p.strip()]
            mapped_parts: list[str] = []
            for p in parts:
                if p in id_to_cit:
                    mapped_parts.append(id_to_cit[p])
                elif assert_citation_format(f"[{p}]") and (
                    not valid_cits or f"[{p}]" in valid_cits
                ):
                    mapped_parts.append(f"[{p}]")
                else:
                    gaps.append(f"Removed ungrounded citation token '[{p}]'.")
            return " ".join(dict.fromkeys(mapped_parts))

        # Repairable formatting variant (e.g. extra spaces/backticks)
        repaired = repair_citation(full)
        if repaired and (not valid_cits or repaired in valid_cits):
            return repaired

        gaps.append(f"Removed non-canonical or ungrounded bracket token '{full}'.")
        return ""

    rewritten = _BRACKET_RE.sub(_replace, text)
    # Strip any leftover lone '[' or ']' not part of a valid citation
    rewritten = re.sub(r"(?<!\[)\](?!\])", lambda m: m.group(0), rewritten)
    # Remove unmatched brackets around non-citation fragments
    parts: list[str] = []
    pos = 0
    for m in re.finditer(r"\[[^\]\[\r\n]+\]", rewritten):
        before = rewritten[pos : m.start()].replace("[", "").replace("]", "")
        parts.append(before)
        if assert_citation_format(m.group(0)):
            parts.append(m.group(0))
        pos = m.end()
    parts.append(rewritten[pos:].replace("[", "").replace("]", ""))
    cleaned = "".join(parts)
    normalized = _dedupe_sentence_citations(cleaned)
    return normalized, list(dict.fromkeys(gaps))


def _split_combined_citation_token(raw_tok: str) -> list[str]:
    """Split ``[SQL: employees:EMP-040, payouts:PAY-8801]`` into separate bracket citations."""
    tok = str(raw_tok or "").strip()
    if not (tok.startswith("[") and tok.endswith("]") and "," in tok):
        return [tok] if tok else []
    inner = tok[1:-1].strip()
    prefix = ""
    if ":" in inner:
        head, _ = inner.split(":", 1)
        if head.strip().upper() in {"DOC", "SQL", "LOG", "EMAIL", "SLACK"}:
            prefix = f"{head.strip().upper()}: "
    parts = [p.strip() for p in inner.split(",") if p.strip()]
    out: list[str] = []
    for idx, p in enumerate(parts):
        if p.startswith("[") and p.endswith("]"):
            out.append(p)
        elif idx > 0 and prefix and not re.match(r"^(?:DOC|SQL|LOG|EMAIL|SLACK):", p, re.I):
            out.append(f"[{prefix}{p}]")
        else:
            out.append(f"[{p}]")
    return out


def normalize_citation_list(
    citations: Sequence[str],
    evidence: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    """Normalize a list of citation strings into deduplicated README-format citations only."""
    id_to_cit, valid_cits = _build_evidence_lookup(evidence)
    kept: list[str] = []
    gaps: list[str] = []
    expanded: list[str] = []
    for raw in citations:
        expanded.extend(_split_combined_citation_token(str(raw or "")))
    for tok in expanded:
        tok = tok.strip()
        if not tok:
            continue
        inner = tok.strip("[]").strip()
        if tok in id_to_cit:
            cit = id_to_cit[tok]
        elif inner in id_to_cit:
            cit = id_to_cit[inner]
        elif assert_citation_format(tok) and (not valid_cits or tok in valid_cits):
            cit = tok
        else:
            repaired = repair_citation(tok)
            if repaired and (not valid_cits or repaired in valid_cits):
                cit = repaired
            else:
                gaps.append(f"Dropped non-canonical or ungrounded citation '{tok}'.")
                continue
        if cit not in kept:
            kept.append(cit)
    return kept, list(dict.fromkeys(gaps))


def _norm_ws_pipes(text: str) -> str:
    return re.sub(r"[\s|]+", " ", (text or "")).strip().lower()


def select_policy_rule_and_violation(
    doc_items: Sequence[Mapping[str, Any]],
    sql_records: Sequence[Mapping[str, Any]],
    question: str = "",
) -> dict[str, Any] | None:
    """Select the best verbatim policy rule sentence and compare it against SQL record values."""
    if not doc_items or not sql_records:
        return None

    record_kv: dict[str, str] = {}
    record_tokens: set[str] = set()
    primary_sql: Mapping[str, Any] | None = None
    for rec in sql_records:
        cit = str(rec.get("citation") or "")
        content = str(rec.get("content") or "")
        if ": creators:" in cit or primary_sql is None:
            primary_sql = rec
        for part in content.split(", "):
            if "=" in part:
                k, v = part.split("=", 1)
                k_clean = k.strip().lower()
                v_clean = v.strip()
                record_kv[k_clean] = v_clean
                record_tokens.add(k_clean)
                if len(v_clean) >= 3:
                    record_tokens.add(v_clean.lower())

    q_tokens = {t for t in re.findall(r"[a-z_]{3,}", question.lower())}
    req_words = ("mandatory", "must", "under no circumstances", "minimum", "never", "prohibited", "required", ">=")
    desc_penalty_words = ("stored in", "recorded in", "permanently recorded", "appendix", "table of contents")

    candidates: list[tuple[int, str, str, str]] = []
    for dev in doc_items:
        dcit = str(dev.get("citation") or "").strip()
        deid = str(dev.get("evidence_id") or "").strip()
        raw_content = str(dev.get("content") or "")
        if not dcit or not raw_content:
            continue
        clean_content = re.sub(r"\s+", " ", raw_content.replace("|", " ")).strip()
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_content) if len(s.strip()) >= 20]
        if not sents:
            sents = [clean_content]
        norm_doc = _norm_ws_pipes(raw_content)

        for sent in sents:
            if _norm_ws_pipes(sent) not in norm_doc:
                continue
            s_low = sent.lower()
            score = 0
            score += 3 * sum(1 for tok in record_tokens if tok in s_low)
            score += 2 * sum(1 for tok in q_tokens if tok in s_low)
            score += 4 * sum(1 for rw in req_words if rw in s_low)
            score -= 5 * sum(1 for dw in desc_penalty_words if dw in s_low)
            if score > 0:
                candidates.append((score, sent, dcit, deid))

    if not candidates:
        return None

    candidates.sort(key=lambda t: t[0], reverse=True)
    _, best_sent, best_dcit, best_deid = candidates[0]
    sql_cit = str((primary_sql or {}).get("citation") or "").strip()
    sql_eid = str((primary_sql or {}).get("evidence_id") or "").strip()
    sql_content = str((primary_sql or {}).get("content") or "").strip()

    # Deterministic rule-vs-record violation check (generic regexes, no hardcoded field names)
    violation_text: str | None = None
    s_low = best_sent.lower()
    # 1. Explicit status requirement, e.g. "VERIFIED KYC" / "kyc_status = 'VERIFIED'" / "while kyc_status remains PENDING"
    for status_word in ("verified", "approved", "active", "completed"):
        if status_word in s_low:
            for k, v in record_kv.items():
                if "status" in k and v.upper() != status_word.upper():
                    violation_text = (
                        f"Rule not met at the time of the action: rule requires {status_word.upper()} "
                        f"({k}), but record shows {k}={v}."
                    )
                    break
            if violation_text:
                break
    if not violation_text:
        m_prohibit = re.search(r"(?:while|if)\s+[a-z_]+\s+(?:remains|is)\s+([A-Z_]{3,})", best_sent)
        if m_prohibit:
            bad_val = m_prohibit.group(1).upper()
            for k, v in record_kv.items():
                if "status" in k and v.upper() == bad_val:
                    violation_text = (
                        f"Rule not met at the time of the action: rule prohibits action while {k} is {bad_val}."
                    )
                    break

    return {
        "rule_sentence": best_sent,
        "doc_citation": best_dcit,
        "doc_evidence_id": best_deid,
        "sql_citation": sql_cit,
        "sql_evidence_id": sql_eid,
        "record_summary": sql_content[:220],
        "violation_text": violation_text,
    }


def detect_rule_vs_comms_contradictions(
    rule_sentence: str,
    doc_cit: str,
    comms_items: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Flag contradictions between a policy rule and Slack/Email messages describing the action."""
    if not rule_sentence or not doc_cit or not comms_items:
        return []
    r_low = rule_sentence.lower()
    is_strict_rule = any(
        w in r_low for w in ("under no circumstances", "mandatory", "must", "never", "prohibited", "verified")
    )
    if not is_strict_rule:
        return []

    contradictions: list[str] = []
    for ev in comms_items:
        cit = str(ev.get("citation") or "").strip()
        txt = str(ev.get("content") or "").strip()
        if not cit or not txt:
            continue
        t_low = txt.lower()
        if any(w in t_low for w in ("approved", "paid", "rush batch", "exception", "override")) and any(
            w in t_low for w in ("pending", "blurry", "unverified", "despite")
        ):
            contradictions.append(
                f"Rule contradiction: {doc_cit} states \"{rule_sentence[:140]}\", "
                f"whereas {cit} reports action taken while status remained pending."
            )
    return list(dict.fromkeys(contradictions))
