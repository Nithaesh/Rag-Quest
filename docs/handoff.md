# Developer B — Integration Readiness & Interface Handoff (Division 3 Checkpoint)

> [!IMPORTANT]
> **Integration Status: UNVERIFIED WITH DEVELOPERS A & C**
> Developer A and Developer C repositories are not present in this workspace. All tool signatures and response envelopes below are **Developer B provisional contracts** ready for team alignment before Division 6 integration.

---

## 1. Structured Tool Signatures (`core/structured/tools.py`)

| Tool Name | Function Signature | Purpose |
| :--- | :--- | :--- |
| `get_schema_cards` | `(store, *, query=None, tables=None, max_cards=5, sqlite_path=None) -> dict` | Retrieve bounded, grounded `SchemaCard` objects |
| `query_sql` | `(store, question, *, max_rows=100, timeout_seconds=5.0, max_repairs=2, generator_fn=None, sqlite_path=None) -> dict` | Schema-card selection -> NL-to-SQL -> validation/repair -> read-only execution |
| `run_validated_sql` | `(store, sql, params=None, *, max_rows=100, timeout_seconds=5.0, include_contributing_keys=True, keys_limit=100, allow_select_star=False, require_bound_filters=True, sqlite_path=None) -> dict` | Validate SQL AST/allowlists/params and execute read-only |
| `search_logs` | `(logs_dir, *, query_text=None, log_files=None, start_utc=None, end_utc=None, actor=None, creator_id=None, resource=None, status=None, tag=None, limit=50, offset=0, dataset_root=None) -> dict` | Stream/filter structured & prose logs with physical line locators |
| `resolve_entity` | `(name_or_id, *, store=None, logs_dir=None, emails_dir=None, slack_dir=None, dataset_root=None, include_log_candidates=True, max_candidates=25, index=None) -> dict` | Deterministic 3-tier entity/identifier resolution without fuzzy merging (Div 4) |
| `build_timeline` | `(entity_ids, *, start=None, end=None, store=None, logs_dir=None, emails_dir=None, slack_dir=None, dataset_root=None, include_candidate_links=True, limit=200, offset=0, index=None) -> dict` | Cross-source chronological UTC timeline preserving unparsed/ambiguous events (Div 4) |

---

## 2. Standard `ToolResponse` Envelope

Every tool returns `ToolResponse.to_dict()`:

- `success` (`bool`)
- `tool_name` (`str`)
- `data` (`dict | list | None`)
- `error` (`{"code": str, "message": str} | None`)
- `source_references` (`list[str]` — `[SQL: <table>:<pk>]` or `[LOG: <file>:<line>]`; always `[]` for SQL aggregates)
- `query_metadata` (`dict` — `original_sql`, `normalized_sql`, `params`, `referenced_tables`, `is_aggregate`, `effective_limit`, `repair_attempts`, `selected_cards`, or log filters)
- `truncation` (`{"truncated": bool, "returned_count": int, ...}`)
- `execution_metadata` (`{"executed_at_utc": str, "duration_ms": float, "db_sha256": str | None, "read_only": true}`)
- `provenance` (`dict` — `snapshot` metadata, `source_tables`, `is_aggregate`, and `aggregate_provenance` when `is_aggregate=True`)

---

## 3. Schema-Card, Citation, Timestamp & Aggregate Provenance Formats

- **Schema Card (`SchemaCard`):** `table_name`, `columns` (`name`, `data_type`, `nullable`, `is_primary_key`, `pk_position`), `primary_key`, `foreign_keys`, `relationships` (`declared` / `empirical` / `candidate`), `approx_row_count`, `semantic_description`, `date_columns`, `monetary_columns`, `known_join_paths`, `source_db_path`, `source_db_sha256`, `imported_at_utc`.
- **Database Snapshot Identifier:** `source_db_sha256` (SHA-256 of `data/raw/mwi_dataset/database/mwi_enterprise.db`: `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`) + `imported_at_utc`.
- **Timestamp Convention:** Original string preserved (`timestamp_raw`), normalized UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ` when timezone-aware), and explicit `timestamp_status` (`valid_utc`, `normalized_to_utc`, `missing`, `ambiguous_no_tz`, `invalid`).
- **Source-Reference Formats:**
  - SQL row: `[SQL: <table>:<primary_key>]`
  - Logs: `[LOG: <filename>:<line_number>]` (CSV header = line `1`, first data row = line `2` proposed; pending A/C confirmation)
  - Emails: `[EMAIL: <email_id>]` | Slack: `[SLACK: <message_id>]`
- **Aggregate Provenance (`provenance["aggregate_provenance"]`):** `is_aggregate=True`, `exact_sql`, `bound_parameters`, `source_tables`, `db_sha256`, `executed_at_utc`, `result`, `result_type` (`scalar_aggregate` | `grouped_aggregate`), `contributing_record_count`, `contributing_primary_keys` (paginated `[SQL: <table>:<pk>]` list), `contributing_keys_truncated`, `keys_limit`, and `citation_note`.

---

## 4. Error Codes & Known Limitations

- **Error codes:** `SQL_VALIDATION_ERROR` / `PROHIBITED_STATEMENT` / `PROHIBITED_CONSTRUCT` / `UNAUTHORIZED_TABLE` / `UNAUTHORIZED_COLUMN` / `UNAUTHORIZED_FUNCTION` / `UNBOUND_FILTER_LITERAL` / `PARAM_COUNT_MISMATCH` / `QUERY_TIMEOUT` / `UNSUPPORTED_SCHEMA_QUESTION` / `OUT_OF_SQL_SCHEMA_SCOPE` / `INVALID_TIME_FILTER` / `STORE_UNAVAILABLE`.
- **Known limitations:** A/C contracts unverified; external LLM `generator_fn` not wired yet (deterministic schema planner active); CSV header offset (`INT-07`) requires A/C agreement; `packages/contracts/*` remain Division 1 placeholders until A/B/C align.

---

## 5. Thin Vertical-Slice Integration Test Plan (for Division 6 / A+B+C Alignment)

1. **Document Retrieval (Developer A):** Query Developer A's retriever for a policy/standard rule and receive a chunk with `[DOC: <filename>#p<page>]`.
2. **Structured SQL Query (Developer B):** Call `query_sql` or `run_validated_sql` for matching entity/payout/incident records and receive `data.rows`, `[SQL: <table>:<pk>]` locators, and `db_sha256`.
3. **Cross-Source Correlation (Developer C + B):** Link the SQL/log entity IDs (e.g., `creator_id` / `emp_id` / `actor_ip`) across `search_logs` (`[LOG: <file>:<line>]`) and SQLite/DuckDB (`[SQL: <table>:<pk>]`).
4. **Evidence Assembly (Developer B + C):** Verify both `[DOC: ...]` (A) and `[SQL: ...]` / `[LOG: ...]` (B) references coexist in Developer C's evidence pool without aggregate rows masquerading as row citations.
5. **Traceable Answer (Developer C):** Produce a final answer asserting only facts backed by verified A/B citations and explicitly flagging any missing/ambiguous items.


---

## 6. Division 4 Cross-Team Contract Mapping Notes (`resolve_entity`, `build_timeline`)

Read-only inspection of Developer C's `origin/developer-c/llm-foundation:core/agents/tool_models.py` confirms:
- `ResolveEntityInput(name_or_id: str)` matches Developer B's primary `name_or_id` parameter in [`resolve_entity`](../core/structured/tools.py) and [`resolve_entity_records`](../core/entities/resolve.py).
- `BuildTimelineInput(entity_ids: list[str], start: str | None = None, end: str | None = None)` matches Developer B's `entity_ids`, `start`, and `end` parameters in [`build_timeline`](../core/structured/tools.py) and [`build_entity_timeline`](../core/entities/timeline.py).
- **Division 6 Adapter Needed:** Developer C's registry wraps all tool outputs in Pydantic `ToolResult(success, tool_name, mode, data, evidence: list[Evidence], error: str | None, metadata)` with `extra="forbid"` input models, whereas Developer B tools return `ToolResponse.to_dict()` and accept injected local store/data paths (`store`, `logs_dir`, `emails_dir`, `slack_dir`). Before Division 6 wiring, a thin adapter layer must inject local data stores and translate `ToolResponse` -> `ToolResult` / `Evidence`, while preserving ambiguity (`ambiguous`, `candidate`, `conflict`) and separating unparsed/ambiguous timeline events from chronologically sorted UTC events.


---

## 7. Division 5 Evidence, Locator Verification & Contradiction Contracts (`core/evidence/`)

- **Core Evidence API (`core/evidence/__init__.py`):**
  - `EvidenceStore` / `EvidenceRecord` / `make_source_evidence` / `make_derived_evidence`: distinguishes original source records (`EV-SRC-*`) cleanly from derived query results (`EV-QRY-*`) and aggregate summaries (`EV-AGG-*`, `original_locator=None`), bounds content (`MAX_CONTENT_CHARS=4000`), and exposes `EvidenceRecord.to_c_evidence_dict()` for Division 6 C `Evidence` projection.
  - `verify_source_locator` / `verify_structured_claims`: verifies `[SQL: <table>:<pk>]`, `[LOG: <filename>:<line>]` (with path traversal blocking, CSV line 1 header rejection, and multiline CSV span resolution), `[EMAIL: <email_id>]`, and `[SLACK: <message_id>]` (preserving `thread_ts_status="missing"`). Document locators (`[DOC: ...]`) explicitly return `verification_status="unsupported"` (`owner="developer-a"`).
  - `build_derivation_provenance` / `decimal_sum` / `decimal_avg`: preserves `Decimal` currency precision, redacts sensitive parameters, tracks missing vs verified DuckDB snapshots, and paginates contributing primary keys.
  - `detect_contradiction_candidates`: scans strictly within an explicitly supplied `EvidenceStore` / `evidence_ids` pool, enforces currency/unit compatibility checks (`UnassessedComparison`), never merges or compares unrelated subjects/transient events, and sets `adjudicated=False`.
- **Developer C `VerifyClaimsInput(claims, store)` Alignment:** Developer B's [`verify_structured_claims`](../core/evidence/verify.py) checks attached structured citation locators only and explicitly delegates semantic claim grounding to Developer C and document citations to Developer A.


---

## 8. Verified Pre-Integration Release State (Stabilisation Gate Passed)

- **Release Branch / Snapshot Target:** `developer-b` (`origin/developer-b`).
- **Verified Stabilisation Fixes Applied:**
  - Removed unused imports in `core/entities/timeline.py` (`DEF-STAB-01`).
  - Fixed `sqlglot 30.36.0` AST connector check in `core/structured/validate.py` (`exp.And`, `exp.Or` no longer falsely rejected as disallowed `exp.Func` calls, enabling compound `AND`/`OR` predicates, `DEF-STAB-02`).
  - Expanded deterministic NL-to-SQL domain status/filter coverage (`FROZEN`, `FAILED_REVERSAL`, `REFUNDED`, `APPEALED`, `DELAYED`, `approved_by IS NULL`, `SEV-1/2/3`, and explicit `AMBIGUOUS_SCHEMA_QUESTION` clarification, `DEF-STAB-03`).
  - Restricted contradiction currency/unit inference in `core/evidence/contradictions.py` away from ID columns (`payout_id`, etc.) (`DEF-STAB-04`).
- **Verified Capabilities Summary (Divisions 1–5):**
  - Full SQLite-to-DuckDB cell parity (`3,299` rows across `11` tables), atomic rollback across fresh/populated/repeated/metadata failure modes, physical log preservation across `6` sources (`48,000` records), `200` emails + `650` Slack messages (`8` `null` `thread_ts` preserved), `9,279` deterministic canonical entity/record IDs (`TP=4, FP=0, FN=0`), and bounded non-adjudicated `EvidenceStore` + locator verifier + `Decimal` provenance + contradiction scan (`Precision=1.0, Recall=1.0`).
- **Remaining Cross-Team Items (Division 6 Scope):**
  1. Thin Pydantic adapters translating Developer B `ToolResponse` / `EvidenceRecord` -> Developer C `ToolResult` / `Evidence` and matching `extra="forbid"` inputs (`GetSchemaCardsInput`, `RunValidatedSqlInput`, `SearchLogsInput`, `VerifyClaimsInput`).
  2. Shared `.venv` alignment (`pytest`, `pydantic`, `langchain*` currently blocked by proxy HTTP 407).
  3. Formal A/B/C sign-off on `INT-07` CSV header line offset, `source_type` taxonomy, `[DOC: ...]` delegation, and `packages/contracts/*`.
