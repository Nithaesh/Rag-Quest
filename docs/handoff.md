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
