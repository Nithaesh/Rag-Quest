"""Controlled NL-to-SQL planning, generation, and bounded validation-repair loop (Division 3)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import yaml

from core.structured.schema import SchemaCard, select_relevant_schema_cards
from core.structured.validate import DEFAULT_MAX_ROWS, SQLValidationError, ValidatedSQL, validate_sql

SQLGeneratorFn = Callable[[str, list[SchemaCard], str | None], tuple[str, list[Any]]]

_ID_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("payouts", "payout_id", re.compile(r"\b(PAY-\d+)\b", re.IGNORECASE)),
    ("creators", "creator_id", re.compile(r"\b(CR-\d+)\b", re.IGNORECASE)),
    ("employees", "emp_id", re.compile(r"\b(EMP-\d+)\b", re.IGNORECASE)),
    ("transactions", "txn_id", re.compile(r"\b(TXN-\d+)\b", re.IGNORECASE)),
    ("transactions", "viewer_id", re.compile(r"\b(VWR-\d+)\b", re.IGNORECASE)),
    ("incidents", "incident_id", re.compile(r"\b(INC-\d{4}-\d+)\b", re.IGNORECASE)),
    ("fraud_overrides", "override_id", re.compile(r"\b(OVR-\d+)\b", re.IGNORECASE)),
    ("dmca_strikes", "strike_id", re.compile(r"\b(STR-\d+)\b", re.IGNORECASE)),
    ("agencies", "agency_id", re.compile(r"\b(AG-\d+)\b", re.IGNORECASE)),
    ("projects", "project_id", re.compile(r"\b(PRJ-\d+)\b", re.IGNORECASE)),
    ("role_permissions", "perm_id", re.compile(r"\b(PERM-\d+)\b", re.IGNORECASE)),
]

_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?)\b")
_TOP_N_RE = re.compile(r"\b(?:top|first|limit)\s+(\d+)\b", re.IGNORECASE)


_CALENDAR_PATH = Path(__file__).resolve().parents[2] / "config" / "calendar.yaml"


def _load_calendar_config() -> tuple[list[tuple[tuple[str, ...], str, str]], dict[str, int]]:
    """Load fiscal quarter/month windows and settlement lags from ``config/calendar.yaml``."""
    if not _CALENDAR_PATH.is_file():
        return [], {}
    raw = yaml.safe_load(_CALENDAR_PATH.read_text(encoding="utf-8")) or {}
    windows: list[tuple[tuple[str, ...], str, str]] = []
    for section in ("quarters", "months"):
        entries = raw.get(section) or {}
        if isinstance(entries, dict):
            for item in entries.values():
                if not isinstance(item, dict):
                    continue
                tokens = tuple(str(t).lower() for t in (item.get("tokens") or []) if t)
                start = str(item.get("start") or "")
                end = str(item.get("end") or "")
                if tokens and start and end:
                    windows.append((tokens, start, end))
    lags_raw = raw.get("settlement_lag_days") or {}
    lags = {str(k): int(v) for k, v in lags_raw.items()} if isinstance(lags_raw, dict) else {}
    return windows, lags


def _apply_lag_iso(iso_ts: str, lag_days: int) -> str:
    if lag_days <= 0:
        return iso_ts
    dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")) + timedelta(days=lag_days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class NL2SQLPlanResult:
    """Outcome of NL-to-SQL planning, validation, and bounded repair."""

    success: bool
    validated_sql: ValidatedSQL | None
    selected_cards: list[str]
    repair_attempts: int
    clarification_needed: bool
    error_code: str | None
    error_message: str | None


def _allowed_schema_from_cards(cards: list[SchemaCard]) -> dict[str, set[str]]:
    return {c.table_name: {col["name"] for col in c.columns} for c in cards}


def _explicit_columns_for_table(card: SchemaCard, alias: str | None = None, limit: int = 20) -> str:
    cols = [col["name"] for col in card.columns[:limit]]
    if alias:
        return ", ".join(f"{alias}.{c}" for c in cols)
    return ", ".join(cols)


def _deterministic_sql_generator(
    question: str,
    selected_cards: list[SchemaCard],
    previous_error: str | None = None,
    *,
    apply_calendar_filter: bool = True,
) -> tuple[str, list[Any]]:
    """Generate parameterized, explicit-column DuckDB SQL from grounded schema cards."""
    if not selected_cards:
        raise SQLValidationError("No matching schema cards available for this question.", code="UNSUPPORTED_SCHEMA_QUESTION")

    q_low = question.lower()
    by_name = {c.table_name: c for c in selected_cards}

    # Check if question explicitly asks about non-SQL sources without SQL entities
    non_sql_terms = ("slack", "email", "emails", "pdf", "docx", "bucket", "acl", "rtmp", "syslog")
    sql_terms = ("table", "sql", "creator", "payout", "employee", "transaction", "strike", "dmca", "override", "incident", "permission", "agency", "project", "channel")
    if any(t in q_low for t in non_sql_terms) and not any(t in q_low for t in sql_terms):
        raise SQLValidationError(
            "Question appears to target unstructured documents, logs, emails, or Slack rather than relational tables.",
            code="OUT_OF_SQL_SCHEMA_SCOPE",
        )

    # Clarify genuinely ambiguous status queries lacking a target entity/table noun
    has_table_hint = any(
        tok in q_low
        for tok in (
            "payout", "creator", "kyc", "employee", "staff", "transaction", "txn",
            "strike", "dmca", "override", "fraud", "incident", "permission", "agency", "project", "channel",
        )
    ) or any(pat.search(question) for _, _, pat in _ID_PATTERNS)
    if not has_table_hint:
        raise SQLValidationError(
            "Question is ambiguous because it does not identify which MWI table or entity (e.g., payouts, creators, transactions, employees) to query.",
            code="AMBIGUOUS_SCHEMA_QUESTION",
        )

    # Extract top-N if requested
    top_m = _TOP_N_RE.search(question)
    req_limit = int(top_m.group(1)) if top_m else 50
    req_limit = max(1, min(req_limit, DEFAULT_MAX_ROWS))

    # Determine primary table & optional declared-FK join tables
    primary_card = selected_cards[0]
    for candidate_name in ("payouts", "transactions", "fraud_overrides", "dmca_strikes", "role_permissions", "incidents", "creators", "employees", "channel_status", "agencies", "projects"):
        if candidate_name in by_name and candidate_name in q_low:
            primary_card = by_name[candidate_name]
            break
    # Prefer payouts if payout-related question and payouts is selected
    if "payout" in q_low and "payouts" in by_name:
        primary_card = by_name["payouts"]
    elif ("transaction" in q_low or "gem" in q_low or "crown" in q_low) and "transactions" in by_name:
        primary_card = by_name["transactions"]

    # Check if a multi-table declared join is relevant (e.g. payouts + creators + employees)
    use_payout_creator_join = (
        primary_card.table_name == "payouts"
        and "creators" in by_name
        and any(
            tok in q_low
            for tok in (
                "creator",
                "kyc",
                "onboarding",
                "tier",
                "handle",
                "fail",
                "failed",
                "unverified",
                "not verified",
                "requirement",
            )
        )
    )
    use_payout_approver_join = (
        primary_card.table_name == "payouts"
        and "employees" in by_name
        and any(tok in q_low for tok in ("approv", "employee", "who"))
    )

    is_count = any(tok in q_low for tok in ("how many", "count", "number of"))
    is_sum = any(tok in q_low for tok in ("total", "sum"))
    is_avg = any(tok in q_low for tok in ("average", "avg", "mean"))

    where_clauses: list[str] = []
    params: list[Any] = []

    # Bind explicit IDs mentioned in the question
    for tbl_name, col_name, pattern in _ID_PATTERNS:
        m = pattern.search(question)
        if m:
            val = m.group(1).upper()
            if tbl_name == primary_card.table_name:
                where_clauses.append(f"t.{col_name} = ?")
                params.append(val)
            elif use_payout_creator_join and tbl_name == "creators" and col_name == "creator_id":
                where_clauses.append("c.creator_id = ?")
                params.append(val)
            elif col_name in {c["name"] for c in primary_card.columns}:
                where_clauses.append(f"t.{col_name} = ?")
                params.append(val)

    # Bind status / tier / department / kyc filters from question terms conservatively
    p_cols = {c["name"] for c in primary_card.columns}
    kyc_filter_applied = False
    if "kyc_status" in p_cols or use_payout_creator_join:
        target_alias = "c" if use_payout_creator_join else "t"
        for kyc_val in ("FAILED", "REJECTED", "PENDING", "VERIFIED"):
            if re.search(rf"\b{kyc_val.lower()}\b", q_low):
                where_clauses.append(f"{target_alias}.kyc_status = ?")
                params.append(kyc_val)
                kyc_filter_applied = True
                break
        if not kyc_filter_applied and any(
            phrase in q_low
            for phrase in (
                "not verified",
                "unverified",
                "failing",
                "failed",
                "fail ",
                "incomplete",
                "without kyc",
            )
        ):
            where_clauses.append(f"{target_alias}.kyc_status <> ?")
            params.append("VERIFIED")
            kyc_filter_applied = True

    if "tier" in p_cols or use_payout_creator_join:
        target_alias = "c" if use_payout_creator_join else "t"
        for tier_val in ("Partner", "Affiliate", "Standard"):
            if re.search(rf"\b{tier_val.lower()}\b", q_low):
                where_clauses.append(f"LOWER({target_alias}.tier) = ?")
                params.append(tier_val.lower())
                break

    if "department" in p_cols:
        for dept in ("Finance", "Engineering", "Infrastructure", "Partnerships", "Trust & Safety", "Legal", "Product", "Communications", "HR"):
            if dept.lower() in q_low:
                where_clauses.append("LOWER(t.department) = ?")
                params.append(dept.lower())
                break

    if "status" in p_cols:
        status_matched = False
        for st in (
            "PAID",
            "PENDING",
            "FROZEN",
            "FAILED_REVERSAL",
            "REFUNDED",
            "FAILED",
            "COMPLETED",
            "SUCCESS",
            "OPEN",
            "RESOLVED",
            "APPEALED",
            "ACTIVE",
            "DELAYED",
        ):
            if re.search(rf"\b{st.lower()}\b", q_low):
                where_clauses.append("LOWER(t.status) = ?")
                params.append(st.lower())
                status_matched = True
                break
        if not status_matched and not kyc_filter_applied and any(
            tok in q_low for tok in ("fail", "failing")
        ):
            where_clauses.append("LOWER(t.status) LIKE ?")
            params.append("fail%")

    if "approved_by" in p_cols and ("unapproved" in q_low or "without approver" in q_low or "missing approved_by" in q_low):
        where_clauses.append("t.approved_by IS NULL")

    if "severity" in p_cols:
        for sev in ("SEV-1", "SEV-2", "SEV-3"):
            if sev.lower() in q_low:
                where_clauses.append("UPPER(t.severity) = ?")
                params.append(sev)
                break

    # Date window filters from config/calendar.yaml (with optional per-table settlement lag)
    date_col = primary_card.date_columns[0] if primary_card.date_columns else None
    matched_window: tuple[str, str] | None = None
    calendar_windows, settlement_lags = _load_calendar_config()
    if apply_calendar_filter and date_col:
        for tokens, start_iso, end_iso in calendar_windows:
            if any(re.search(rf"\b{tok}\b", q_low) for tok in tokens):
                lag_days = settlement_lags.get(f"{primary_card.table_name}.{date_col}", 0)
                matched_window = (start_iso, _apply_lag_iso(end_iso, lag_days))
                break
    if date_col and matched_window is not None:
        where_clauses.append(f"t.{date_col} >= ?")
        params.append(matched_window[0])
        where_clauses.append(f"t.{date_col} < ?")
        params.append(matched_window[1])
    else:
        dates = _ISO_DATE_RE.findall(question)
        if date_col and len(dates) >= 2:
            d0 = dates[0] if "T" in dates[0] else f"{dates[0]}T00:00:00Z"
            d1 = dates[1] if "T" in dates[1] else f"{dates[1]}T23:59:59Z"
            where_clauses.append(f"t.{date_col} >= ?")
            params.append(d0)
            where_clauses.append(f"t.{date_col} <= ?")
            params.append(d1)

    # Build FROM + JOIN
    from_sql = f"FROM {primary_card.table_name} AS t"
    select_cols = [col["name"] for col in primary_card.columns[:20]]
    select_parts = [f"t.{c}" for c in select_cols]
    selected_names = set(select_cols)
    if use_payout_creator_join:
        from_sql += " JOIN creators AS c ON t.creator_id = c.creator_id"
        for col in by_name["creators"].columns[:20]:
            cname = col["name"]
            if cname not in selected_names:
                select_parts.append(f"c.{cname}")
                selected_names.add(cname)
    if use_payout_approver_join:
        from_sql += " LEFT JOIN employees AS e ON t.approved_by = e.emp_id"
        select_parts.extend(["e.name AS approver_name", "e.role AS approver_role"])
    select_list = ", ".join(select_parts)

    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    # Aggregation handling
    if is_count or is_sum or is_avg:
        money_col = None
        for cand in ("net_inr", "gross_inr", "amount_inr", "platform_fee_inr", "commission_pct"):
            if cand in p_cols and (cand in q_low or money_col is None):
                money_col = cand
                if cand in q_low:
                    break
        agg_exprs: list[str] = ["COUNT(*) AS record_count"]
        if (is_sum or "payout" in q_low or "amount" in q_low) and money_col:
            agg_exprs.append(f"SUM(t.{money_col}) AS total_{money_col}")
        if is_avg and money_col:
            agg_exprs.append(f"AVG(t.{money_col}) AS avg_{money_col}")

        group_col = None
        for g_cand in ("status", "tier", "department", "kyc_status", "item_type", "severity"):
            if f"by {g_cand}" in q_low or f"per {g_cand}" in q_low:
                if g_cand in p_cols:
                    group_col = f"t.{g_cand}"
                elif use_payout_creator_join and g_cand in {"tier", "kyc_status"}:
                    group_col = f"c.{g_cand}"
                break

        if group_col:
            sql = f"SELECT {group_col}, {', '.join(agg_exprs)} {from_sql}{where_sql} GROUP BY {group_col} ORDER BY record_count DESC LIMIT {req_limit}"
        else:
            sql = f"SELECT {', '.join(agg_exprs)} {from_sql}{where_sql} LIMIT 1"
        return sql, params

    # Ordering for detail queries
    order_sql = ""
    if any(tok in q_low for tok in ("highest", "largest", "major", "biggest", "top")):
        sort_col = next((c for c in ("net_inr", "gross_inr", "amount_inr", "watch_hours_q3", "strike_count") if c in p_cols), None)
        if sort_col:
            order_sql = f" ORDER BY t.{sort_col} DESC"
    elif any(tok in q_low for tok in ("latest", "recent", "newest")) and date_col:
        order_sql = f" ORDER BY t.{date_col} DESC"
    elif primary_card.primary_key:
        order_sql = f" ORDER BY t.{primary_card.primary_key[0]} ASC"

    sql = f"SELECT {select_list} {from_sql}{where_sql}{order_sql} LIMIT {req_limit}"
    return sql, params


def _attempt_deterministic_repair(
    bad_sql: str,
    error: SQLValidationError,
    selected_cards: list[SchemaCard],
) -> str | None:
    """Attempt safe structural repair only for non-adversarial recoverable defects (e.g. SELECT *)."""
    if error.code == "SELECT_STAR_PROHIBITED" and len(selected_cards) == 1:
        cols = _explicit_columns_for_table(selected_cards[0])
        return re.sub(r"^\s*SELECT\s+\*", f"SELECT {cols}", bad_sql, count=1, flags=re.IGNORECASE)
    return None


def plan_and_validate_nl_sql(
    question: str,
    schema_cards: list[SchemaCard],
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_cards: int = 5,
    max_repairs: int = 2,
    generator_fn: SQLGeneratorFn | None = None,
) -> NL2SQLPlanResult:
    """Select schema cards, generate parameterized SQL, validate, and run bounded repair."""
    if not question or not question.strip():
        return NL2SQLPlanResult(
            success=False,
            validated_sql=None,
            selected_cards=[],
            repair_attempts=0,
            clarification_needed=True,
            error_code="EMPTY_QUESTION",
            error_message="Question cannot be empty.",
        )

    selected = select_relevant_schema_cards(schema_cards, query=question, max_cards=max_cards)
    if not selected:
        return NL2SQLPlanResult(
            success=False,
            validated_sql=None,
            selected_cards=[],
            repair_attempts=0,
            clarification_needed=True,
            error_code="UNSUPPORTED_SCHEMA_QUESTION",
            error_message="No relational schema tables match the question; clarify target entities or use document/log tools.",
        )

    allowed_schema = _allowed_schema_from_cards(schema_cards)
    gen = generator_fn or _deterministic_sql_generator
    last_error: str | None = None
    attempts = 0
    selected_names = [c.table_name for c in selected]

    while attempts <= max_repairs:
        try:
            raw_sql, params = gen(question, selected, last_error)
        except SQLValidationError as exc:
            return NL2SQLPlanResult(
                success=False,
                validated_sql=None,
                selected_cards=selected_names,
                repair_attempts=attempts,
                clarification_needed=exc.code in {
                    "UNSUPPORTED_SCHEMA_QUESTION",
                    "OUT_OF_SQL_SCHEMA_SCOPE",
                    "AMBIGUOUS_SCHEMA_QUESTION",
                },
                error_code=exc.code,
                error_message=exc.message,
            )

        try:
            validated = validate_sql(raw_sql, allowed_schema, params=params, max_rows=max_rows)
            return NL2SQLPlanResult(
                success=True,
                validated_sql=validated,
                selected_cards=selected_names,
                repair_attempts=attempts,
                clarification_needed=False,
                error_code=None,
                error_message=None,
            )
        except SQLValidationError as val_exc:
            last_error = f"{val_exc.code}: {val_exc.message}"
            if attempts >= max_repairs:
                return NL2SQLPlanResult(
                    success=False,
                    validated_sql=None,
                    selected_cards=selected_names,
                    repair_attempts=attempts,
                    clarification_needed=False,
                    error_code=val_exc.code,
                    error_message=val_exc.message,
                )
            if generator_fn is None:
                repaired = _attempt_deterministic_repair(raw_sql, val_exc, selected)
                if repaired is None:
                    return NL2SQLPlanResult(
                        success=False,
                        validated_sql=None,
                        selected_cards=selected_names,
                        repair_attempts=attempts,
                        clarification_needed=False,
                        error_code=val_exc.code,
                        error_message=val_exc.message,
                    )
                # Re-validate repaired SQL via the next loop iteration
                def _repaired_gen(_q: str, _c: list[SchemaCard], _e: str | None, s: str = repaired, p: list[Any] = params) -> tuple[str, list[Any]]:
                    return s, p

                gen = _repaired_gen
            attempts += 1

    return NL2SQLPlanResult(
        success=False,
        validated_sql=None,
        selected_cards=selected_names,
        repair_attempts=attempts,
        clarification_needed=False,
        error_code="REPAIR_EXHAUSTED",
        error_message=last_error or "Failed to generate valid SQL.",
    )
