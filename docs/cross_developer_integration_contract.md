# Cross-Developer Integration Contract (Developer B Specification)

**Status:** Provisional Developer B Contract — Ready for A/B/C Division 6 Alignment
**Base Commit / Branch:** `developer-b` (`origin/developer-b`)
**Companion Docs:** [`docs/developer_b_integration_handoff.md`](./developer_b_integration_handoff.md), [`docs/developer_b_known_issues.md`](./developer_b_known_issues.md)

---

## A. Source Identity & Canonical Identifiers

Identifiers must be preserved verbatim across document ingestion (A), structured ingestion/resolution (B), and agent evidence assembly (C):

| Source / Domain | Identifier Format & Examples | Ownership / Preservation Rule |
| :--- | :--- | :--- |
| **Employees** | `EMP-001`..`EMP-060` (`employees.emp_id`) | Canonical entity ID; also linked to `slack/users.json:emp_id` (`60/60`) |
| **Creators** | `CR-101`..`CR-601` (`creators.creator_id`) | Canonical entity ID; do **not** confuse with `payout_id` |
| **Agencies** | `AG-01`..`AG-12` (`agencies.agency_id`) | Canonical entity ID; `creators.agency_id` may be `NULL` (`22` creators) |
| **Slack Users & Viewers** | `U-001`..`U-060`, `VWR-xxxx` | `U-xxx` resolves deterministically to `emp_id` only when unambiguous and non-conflicting |
| **Emails** | `EM-0001`..`EM-0200`, threads `THR-0001`.. | Developer A/B must preserve exact `email_id` (`200/200` unique) |
| **Slack Messages** | `SL-0001`..`SL-0650` | Developer A/B must preserve exact `message_id` (`650/650` unique) |
| **SQL Record PKs (Non-Entity)** | `TXN-00001`, `PAY-8001`, `STR-001`, `OVR-101`, `INC-2026-008`, `PRJ-01`, `PERM-0001` | Marked `is_record_identifier=True` in `resolve.py` — resolved as record types (e.g., `payout_record`), **never** auto-merged into a person entity |
| **Composite SQL PKs** | `pk_val_1\|pk_val_2` | Pipe-joined in PK order inside `[SQL: <table>:<pk1>|<pk2>]` |
| **Log Events** | `LOG:<filename>:<line_start>` | Deterministic synthetic event ID anchored to physical file line |

---

## B. Timestamp Conventions & Ambiguity Policy

`core/structured/schema.py:parse_utc_timestamp` and `core/structured/profile.py:_classify_iso_timestamp` enforce:
1. **UTC & Offset-Aware (`valid_utc`, `normalized_to_utc`):** Timestamps ending in `Z` (`2026-10-01T01:08:50Z`) or carrying an explicit offset (`+05:30`, `-04:00`) are converted accurately to UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`, preserving fractional seconds when present), while retaining `timestamp_raw`.
2. **Naive Timestamps (`ambiguous_no_tz`):** Date+time strings lacking `Z` or `+-HH:MM` (e.g. `2026-07-01T10:00:00`) **MUST NOT silently be interpreted as UTC**. They keep `timestamp_utc = None`, emit explicit ambiguity warnings in profiling, and are isolated in `TimelineBuildResult.unparsed_or_ambiguous_events`.
3. **Missing / Empty (`missing`):** `None` or `""` (including the **`8` non-reply root Slack messages** with `thread_ts: null` — `SL-0051`, `SL-0115`, `SL-0161`, `SL-0266`, `SL-0301`, `SL-0322`, `SL-0349`, `SL-0379`) must be retained explicitly with `timestamp_utc = None` and never fabricated or silently dropped (`SL-0051` stays on timelines via `timestamp_utc`).
4. **Unparseable / Calendar-Invalid (`invalid`):** Malformed strings or invalid calendar dates (`2026-02-30T25:99:99Z`) are classified `invalid`, kept out of UTC chronological sorting, and surfaced in `unparsed_or_ambiguous_events`.
5. **Conflicting Multi-Field Log Timestamps (`ambiguous_conflicting_timestamps`):** When a single log record contains conflicting event-level timestamp fields, `timeline.py` flags the conflict and moves the event to `unparsed_or_ambiguous_events` rather than picking one arbitrarily.

---

## C. Citation & Locator Conventions

| Source Type | Canonical Locator Format | Owner / Verifier Behavior (`core/evidence/verify.py`) |
| :--- | :--- | :--- |
| **SQL Row** | `[SQL: <table>:<primary_key>]` (or `<k1>|<k2>`) | Re-queries DuckDB read-only via `?`-bound PK filter; rejects keyless tables (`unsupported`) and internal `_mwi_import_metadata` |
| **Log Line** | `[LOG: <filename>:<line_number>]` | Enforces single-filename path traversal block (`PATH_TRAVERSAL_BLOCKED`), resolves physical line ranges incl. multiline CSV |
| **Email** | `[EMAIL: <email_id>]` | Verifies existence in `emails/emails.json` by exact `email_id` |
| **Slack Message** | `[SLACK: <message_id>]` | Verifies existence in `slack/messages.json` by exact `message_id` |
| **Document Chunk** | `[DOC: <filename>#p<page>]` | **Owner: Developer A.** Developer B's `verify_source_locator` explicitly returns `verification_status="unsupported"` (`owner="developer-a"`) |

### Provisional CSV Physical Line Convention (`INT-07` — Pending A/C Sign-Off)
Developer B currently implements:
- Physical line `1` = CSV header row (`verify_source_locator` rejects `[LOG: *.csv:1]` as `not_found`, `is_csv_header=True`).
- Physical line `2` = first data row (`data_row_index=0`, `data_row_number=1`), preserving `[physical_line_start..physical_line_end]` for multiline quoted CSV records (`gifting_events.csv`, `payment_gateway.csv`).
- **Agreement Status:** **PENDING FORMAL A/B/C SIGN-OFF** before Division 6 convergence.

---

## D. Evidence & Provenance Contract (`core/evidence/`)

- **Namespaces & Non-Collision:**
  - `source_record` (`EV-SRC-<sha256>`): Raw records from SQL rows, log lines, emails, or Slack messages. Requires non-empty `original_locator` (`ValueError` otherwise).
  - `derived_query_result` (`EV-QRY-<sha256>`): Result set summary of a non-aggregate SQL query (`original_locator = None`).
  - `derived_aggregate` (`EV-AGG-<sha256>`): Summary of an SQL aggregate (`COUNT`/`SUM`/`AVG`/`MIN`/`MAX` or `GROUP BY`), always enforcing `original_locator = None` and `source_references = []` so aggregates never impersonate raw row citations.
- **Content Bounding & `Decimal` Exactness:** Text payloads are bounded at `MAX_CONTENT_CHARS = 4000` (`content_truncated` flag set). Monetary calculations in `provenance.py` use `decimal_sum` / `decimal_avg` (`Decimal`, finite validation). Bound parameters containing sensitive tokens (`password`, `secret`, `token`, `api_key`, etc.) are scrubbed to `<REDACTED>`.
- **Snapshot Verification & Contributing Keys:** `DerivationProvenance` captures `exact_sql`, `bound_parameters`, `source_tables`, `snapshot` (`verified_snapshot` when `source_db_sha256` present), `executed_at_utc`, `contributing_record_count`, and paginated `contributing_primary_keys` (`[SQL: <table>:<pk>]`, bounded by `keys_limit` / `keys_offset`).
- **Critical Verification Semantics (`verify_structured_claims`):**
  > **Successful locator verification does not prove that a claim is true.**
  > `verify_source_locator` and `verify_structured_claims` confirm only that attached structured locators (`[SQL:]`, `[LOG:]`, `[EMAIL:]`, `[SLACK:]`) exist in the underlying data and match their source record structure. Claim-level semantic faithfulness, logical entailment, and `[DOC: ...]` verification belong to Developer C and Developer A respectively.

---

## E. SQL Execution Interface (`core/structured/{validate,nl2sql,tools}.py`)

- **Strict Read-Only Policy:** Connects with `DuckDBStore.connect(read_only=True)`. Only single-statement `SELECT` / `WITH ... SELECT` / `UNION` read queries are permitted. Multi-statements, DDL/DML, `PRAGMA`, `ATTACH`, `COPY`, `read_*()`, `information_schema`, `src_sqlite.*`, `_mwi_import_metadata`, `SELECT *` (by default), `CROSS JOIN`, and inline filter literals (`require_bound_filters=True`) are rejected cleanly via `SQLValidationError`.
- **Schema Allowlist & Resource Bounds:** Validated against lowercase table & column sets derived from `SchemaCard`s plus `_ALLOWED_FUNC_NAMES` (`count`, `sum`, `avg`, `min`, `max`, `coalesce`, `nullif`, `ifnull`, `abs`, `round`, `cast`, `lower`, `upper`, `trim`, `length`, `substr`, `substring`, `strftime`, `date`, `date_trunc`, `extract`). Enforces `MAX_SQL_LENGTH=8000`, `MAX_PARAMS=100`, `MAX_JOINS=5`, `MAX_CTES=3`, `MAX_SUBQUERIES=3`, `ABSOLUTE_MAX_ROWS=500`, and `threading.Timer` calling `conn.interrupt()` (`timeout_seconds`).
- **Deterministic NL-to-SQL Clarification vs. LLM Generation:** `query_sql` currently uses deterministic pattern matching (`_deterministic_sql_generator`), NOT an active LLM-powered NL-to-SQL pipeline. Ambiguous or out-of-scope questions return `success=False`, `data={"clarification_needed": True, ...}`, and error code `AMBIGUOUS_SCHEMA_QUESTION` or `OUT_OF_SQL_SCHEMA_SCOPE`. External LLM `generator_fn` injection is supported via parameter hook once Developer C connects `core/llm/`.

---

## F. Confirmed API & Schema Mismatches Requiring Division 6 Alignment

| # | Area | Developer B Current Implementation | Expected Integration Interface (Dev C / A) | Exact Discrepancy | Proposed Resolution | Owner | Blocks Integration? |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Tool Response Envelope** | `tools.py` returns plain `dict` from `ToolResponse.to_dict()` (`source_references`, `query_metadata`, `truncation`, `execution_metadata`, `provenance`) | Dev C Pydantic `ToolResult(success, tool_name, mode, data, evidence: list[Evidence], error: str \| None, metadata)` | Key names & flat error dict (`{"code", "message"}` vs `str \| None`) and nested `Evidence` list differ; `pydantic` not installed in B `.venv` | Keep Dev B `ToolResponse` unchanged; add thin Division 6 adapter mapping `ToolResponse` -> `ToolResult` & `Evidence` | **C + B** | **Yes** (for C runtime tool wiring; non-blocking for B standalone) |
| 2 | **Tool Input Injection & `extra="forbid"`** | `tools.py` requires caller-passed `store`, `logs_dir`, `emails_dir`, `slack_dir`, `dataset_root` kwargs | Dev C inspected `tool_models.py` uses Pydantic `extra="forbid"` without local paths (e.g., `ResolveEntityInput(name_or_id)`) | Passing local path/store kwargs or ignoring extra params fails Pydantic `extra="forbid"` | Add Division 6 dependency-injected wrapper binding paths/`DuckDBStore` outside C schemas | **C + B** | **Yes** (for C runtime wiring) |
| 3 | **Document Citations `[DOC: ...]`** | `verify_source_locator` returns `verification_status="unsupported"`, `owner="developer-a"` | Developer A vector retriever owns PDF/DOCX pages & chunks | B cannot verify `[DOC: ...]` page numbers or content | C verification orchestrator routes `[DOC:]` locators to A and `[SQL/LOG/EMAIL/SLACK:]` to B | **A + C + B** | **No** (explicitly delegated cleanly) |
| 4 | **CSV Line Offset (`INT-07`)** | CSV header = line `1`, first data row = line `2` (`physical_line_start`/`end`) | Unconfirmed with A/C | Off-by-one discrepancy if A/C number CSV rows starting at row 1 (`header` = 0) | Confirm physical 1-based line rule across A/B/C in Division 6 kickoff | **A + B + C** | **Yes** (for cross-team CSV citations) |
| 5 | **Shared Contracts Package (`packages/contracts/*`)** | 4 files remain 1-line `"""Placeholder module."""`; `docs/citation_policy.md` is 3 lines | Canonical shared models across A, B, and C | No compiled shared contract module exists yet | Populate `packages/contracts/*` during Division 6 once Pydantic & schemas align | **A + B + C** | **No** (deferred Dev 6 convention) |
| 6 | **`.venv` & Test Runner Compatibility** | `.venv` has `Python 3.12.0`, `duckdb 2.0.1`, `sqlglot 30.36.0`; `pytest`/`pydantic`/`langchain*` missing due to proxy `HTTP 407` | C uses `pytest` and `langchain_core`/`pydantic` (`tests/test_llm_infrastructure.py`) | `unittest discover -s tests` errors on `test_llm_infrastructure.py` (`ModuleNotFoundError: pytest`) | Provision unified `.venv` with wheels/proxy auth before Division 6 integration | **Env / C + B** | **Yes** (for unified `core/llm/` + Div 6 tests; B runs under `unittest`) |
