# Developer B — Comprehensive Project Audit & Division 4 Readiness Review

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)  
**Scope Audited:** Division 1 (Foundation & Profiling), Division 2 (DuckDB Storage & Ingestion), Division 3 (Schema Cards, NL-to-SQL & Safe SQL Execution)  
**Review Date:** 2026-12-02  
**Branch / Base:** `developer-b` at commit `bcee2ad` (tracking `origin/developer-b`) + uncommitted audit remediation diff  

---

## Section A — Executive Summary

**Overall Stage-Transition Verdict:** **READY WITH LIMITATIONS**

Divisions 1, 2, and 3 form a cohesive, modular, security-hardened structured-intelligence pipeline grounded directly against the official MWI dataset (`44` files, `10,896,280` bytes; `11` SQLite tables; `6` log files; `200` emails + `2` attachments; `7` Slack channels / `60` users / `650` messages; `30` documents). During this comprehensive audit, every SQL validation rule, DuckDB execution path, log/comms parser, and cross-team interface against `origin/developer-a` and `origin/developer-c/llm-foundation` (inspected read-only) was verified directly against live code and outputs.

Four verified defects and one live concurrency/interruption test gap discovered during the audit were fixed inside `core/structured/validate.py`, `core/structured/tools.py`, `tests/test_sql_validation.py`, and `tests/test_duckdb_store.py`. After remediation, **all `33/33` Developer B unit, integration, concurrency, live interruption, and adversarial security tests pass** under `.venv/Scripts/python.exe`. Unittest auto-discovery (`unittest discover -s tests`) still reports `1` collection error in Developer C's shared baseline file `tests/test_llm_infrastructure.py` due to missing `pytest` / `langchain_core` in the local proxy-restricted `.venv`.

| Division | Scope | Implementation State | Verification State | Readiness Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Division 1** | Foundation, environment, read-only profiler, data dictionary | Complete (`core/structured/profile.py`, `scripts/profile_dataset.py`, `docs/data_dictionary.md`) | `12/12` tests pass; raw DB integrity `[('ok',)]`; 44-file inventory verified | **READY** (with `docs/citation_policy.md` & `.gitignore` tracking caveats noted) |
| **Division 2** | DuckDB analytical store, log ingestion, Email/Slack loaders | Complete (`duckdb_store.py`, `schema.py`, `logs.py`, `comms_loader.py`) using live `duckdb 2.0.1` | `14/14` tests pass (`9` store + `3` logs + `2` comms), including multi-thread read concurrency & rollback | **READY** (`INT-07` CSV header line offset awaits formal A/C sign-off) |
| **Division 3** | Schema cards, AST SQL validator, NL-to-SQL planner, structured tools | Complete (`schema.py`, `validate.py`, `nl2sql.py`, `tools.py`) using `sqlglot 30.36.0` | `7/7` test methods pass (`43` adversarial SQL sub-cases, live timeout interruption, CTE aggregate provenance, `search_logs`) | **READY WITH LIMITATIONS** (deterministic NL2SQL active; A/C `ToolResponse` vs `ToolResult` adapter deferred to integration) |

---

## Section B — Division-Wise Technical Review

### B.1 Division 1 — Foundation, Environment & Dataset Profiling

- **Implemented Components:**
  - `core/structured/profile.py`: Read-only recursive file discovery (`discover_files`), conservative format detection (`detect_file_format`), read-only SQLite profiling (`profile_sqlite_database` using `file:...?mode=ro` URI, `PRAGMA integrity_check`, `PRAGMA foreign_key_check`), structured/document header inspection (`inspect_structured_file`, `inspect_document_file`), sanitized Markdown summary rendering (`generate_markdown_summary`), and output writer (`write_profile_outputs`).
  - `scripts/profile_dataset.py`: CLI entry point emitting `data/profile/dataset_profile.json` and `data/profile/dataset_profile_summary.md`.
  - `docs/data_dictionary.md`: Complete verified schema and dataset map covering all 11 SQLite tables, 6 logs, emails, Slack, and 30 documents.
  - `tests/test_profile.py`: 12 unit tests covering malformed JSON/JSONL, unexpected encodings, unreadable files, paths with spaces, composite/nullable PK detection, ambiguous/invalid timestamps, empty datasets, and non-leakage of sensitive raw values into Markdown summaries.
- **Strengths:** Strict read-only SQLite access prevents accidental WAL/journal mutation; zero PII or email/Slack bodies leak into Markdown profile summaries.
- **Remaining Gaps:**
  - `packages/contracts/__init__.py`, `models.py`, `citations.py`, and `source_identity.py` remain 1-line placeholders (`"""Placeholder module."""`) pending Pydantic availability and A/B/C contract convergence.
  - `docs/citation_policy.md` remains a 3-line placeholder, and `docs/architecture.md` / `docs/developer_b_workflow.md` retain pre-Division-2/3 status labels.

### B.2 Division 2 — Structured Storage & Ingestion

- **Implemented Components:**
  - `core/structured/duckdb_store.py`: `DuckDBStore` (`read_only` connection wrapper, `import_sqlite_database` with source SHA-256 tracking via `compute_file_sha256`, `_mwi_import_metadata` snapshot ledger, `fetch_rows`, `table_exists`), conservative SQLite-to-DuckDB mapping (`sqlite_type_to_duckdb` mapping `REAL`/`FLOAT`/`DOUBLE` to `DOUBLE`, `INTEGER` to `BIGINT`, etc.), and explicit `DuckDBUnavailableError`.
  - `core/structured/schema.py` (Div 2 parts): `inspect_sqlite_schema_metadata`, `SourceSchemaMetadata`, `ColumnMetadata`, `RelationshipMetadata`, `known_cross_source_candidates`, `parse_utc_timestamp` -> `ParsedTimestamp` (preserving `timestamp_raw`, normalized UTC `timestamp_utc`, and `timestamp_status`: `valid_utc`, `normalized_to_utc`, `missing`, `ambiguous_no_tz`, `invalid`), plus JSON-safe `serialize_value` / `serialize_record` handling `Decimal`, `datetime`, `NaN`/`Inf`, `bytes`, and scalar conversions.
  - `core/structured/logs.py`: Streaming parsers (`iter_log_records`, `load_log_file`, `load_logs_directory`) returning `LogRecord` with exact 1-based physical line numbers (`line_number`) across plain-text mixed key=value + syslog (`auth_access.log`, `moderation_audit.log`, `rtmp_ingest.log`), JSON Lines (`cloud_acl_audit.json`), and CSV (`gifting_events.csv`, `payment_gateway.csv`).
  - `core/structured/comms_loader.py`: Loaders (`load_emails`, `load_slack`) preserving canonical IDs (`EM-xxxx`, `THR-xxxx`, `SL-xxxx`, `CH-xx`, `U-xxx`), `AttachmentRef` resolution, and explicit handling of Slack `thread_ts: null` (`8/650` non-reply messages).
- **Verified Behaviors:**
  - Live `duckdb 2.0.1` executes on Python `3.12.0` (`test_duckdb_import_repeatable_and_parity_live`, `test_real_sqlite_snapshot_and_schema_metadata_read_only`).
  - Import swaps staged tables inside a transaction (`_staging_*`), preserving unrelated DuckDB tables (`test_unrelated_duckdb_table_survives_sqlite_reimport`) and rolling back atomically on mid-import failure (`test_duckdb_mid_import_failure_rolls_back_atomically`).
  - Newly verified multi-threaded `read_only=True` concurrency test (`test_concurrent_read_only_connections`, 8 parallel `fetch_rows` calls across `4` worker threads) passed cleanly because `DuckDBStore` opens isolated short-lived connections per call.

### B.3 Division 3 — Schema Cards, NL-to-SQL & Safe SQL Execution

- **Implemented Components:**
  - `core/structured/schema.py` (Div 3 parts): `SchemaCard`, `build_schema_cards_from_duckdb`, and `select_relevant_schema_cards` (stop-word filtered lexical scoring + 1-hop declared FK neighborhood expansion, bounded by `max_cards`).
  - `core/structured/validate.py`: Multi-layer read-only gate (`validate_sql` -> `ValidatedSQL`):
    1. Length cap (`MAX_SQL_LENGTH = 8000`) & param sequence/count/type cap (`MAX_PARAMS = 100` added in audit).
    2. Lexical scanner stripping comments (`--`, `/* ... */`) and rejecting stacked statements (`;`), `$named` / `:named` params, external table-function calls (`read_csv`, `read_parquet`, `duckdb_*`), and administrative keywords outside quoted string literals (`PRAGMA`, `ATTACH`, `INSTALL`, `COPY`, `LOAD`, etc.).
    3. `sqlglot 30.36.0` (DuckDB dialect) single-statement AST inspection permitting only `exp.Select` / `exp.Union`, blocking prohibited AST nodes (`Insert`, `Update`, `Delete`, `Drop`, `Create`, `Alter`, `Command`, `Cross` joins, etc.), enforcing `MAX_CTES = 3`, `MAX_JOINS = 5`, `MAX_SUBQUERIES = 3`.
    4. Strict lowercase allowlists on tables, aliases, columns (including qualified `tbl.col` and unqualified column scope checks across CTEs), functions (`_SAFE_FUNCTIONS`), zero `SELECT *` / `table.*` unless explicitly allowed, and mandatory `?` parameter binding in `WHERE`/`HAVING` (extended in audit to cover `BETWEEN`, bare `Boolean`, and bare `Literal`).
    5. Mandatory outer `LIMIT` injection/clamping (`DEFAULT_MAX_ROWS = 100`, `ABSOLUTE_MAX_ROWS = 500`).
  - `core/structured/nl2sql.py`: `plan_and_validate_nl_sql` with optional pluggable `generator_fn` hook, bounded repair loop (`max_repairs`), out-of-scope schema rejection (`UNSUPPORTED_SCHEMA_QUESTION`, `OUT_OF_SQL_SCHEMA_SCOPE`), and deterministic rule/schema planner (`_deterministic_sql_generator`).
  - `core/structured/tools.py`: Four standardized tools returning `ToolResponse.to_dict()`: `get_schema_cards`, `run_validated_sql`, `query_sql`, and `search_logs`. Includes `threading.Timer` calling `conn.interrupt()` timeout protection and `_compute_aggregate_provenance` (returning `source_references=[]` on aggregate SQL while recording `exact_sql`, `bound_parameters`, `source_tables`, `db_sha256`, `contributing_record_count`, paginated `contributing_primary_keys`, and explicit citation note).

---

## Section C — Architecture & Code Quality Review

1. **Modularity & Ownership Cleanliness:** All Developer B modules reside cleanly inside `core/structured/` (`__init__.py` exports `49` symbols cleanly), with zero edits to Developer A (`core/ingest/`, `core/retrieval/`) or Developer C (`core/agents/`, `core/llm/`) files.
2. **Helper Reuse:** `parse_utc_timestamp` and `serialize_record` in `schema.py` are reused consistently across `duckdb_store.py`, `logs.py`, `comms_loader.py`, and `tools.py` rather than duplicated.
3. **DuckDB Connection & Concurrency Model:** `DuckDBStore` uses short-lived per-operation connections (`duckdb.connect(str(self.db_path), read_only=...)` inside `try/finally`) instead of holding a global shared cursor/connection. Multi-threaded reads work safely; however, DuckDB's single-writer file lock still prohibits concurrent write+write or external process write + read contention (appropriate for an analytical store built in batch ingest and queried read-only during investigation).
4. **Architectural Coupling & Limitations:**
   - **Deterministic NL-to-SQL Fallback:** No LLM API client or credentials are wired; `nl2sql.py` relies on `_deterministic_sql_generator` for common analytical templates until Developer C supplies an LLM-backed `generator_fn`.
   - **Provisional Envelope (`ToolResponse`):** Structured tool outputs do not match Developer C's Pydantic `ToolResult` / `Evidence` models directly (see Section G).

---

## Section D — Complete Defect Register

| ID | Severity | Category | Component / Location | Status | Root Cause | Fix / Recommended Action |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **AUD-01** | High | Security / Resource Exhaustion | `core/structured/validate.py` (`_validate_params`, line 22 & 241) | **FIXED** | `_validate_params` validated types/finiteness but placed no upper bound on parameter count (`len(params)`), allowing huge `IN (?, ?, ...)` bindings up to `MAX_SQL_LENGTH`. | Added `MAX_PARAMS = 100` check raising `SQLValidationError(..., code="PARAM_LIMIT_EXCEEDED")` and adversarial test `excessive_params` (`tests/test_sql_validation.py`). |
| **AUD-02** | High | Security / Filter Bypass | `core/structured/validate.py` (`_validate_select_tree`, lines 452–472) | **FIXED** | Bound-filter inspection omitted `exp.Between` (allowing `WHERE net_inr BETWEEN 100 AND 5000` inline literals) and ignored standalone `exp.Boolean` (`WHERE TRUE`) or bare `exp.Literal` (`WHERE ... OR 1`). | Added `exp.Between` to comparison checks (`UNBOUND_FILTER_LITERAL`) and rejected bare `exp.Boolean` and `exp.Literal` filter predicates (`CONSTANT_FILTER_PROHIBITED`), with 3 adversarial tests (`unbound_between_literal`, `bare_true_predicate`, `bare_or_literal`). |
| **AUD-03** | Medium | Correctness / Aggregate Provenance | `core/structured/tools.py` (`_extract_provenance_query_params`, lines 65–85 & 112) | **FIXED** | Prior helper `_extract_where_params` skipped CTE `WITH` placeholders when rewriting an aggregate query for `_compute_aggregate_provenance`, risking positional parameter mismatch/silent `None` count on parameterized CTE aggregates. | Replaced with `_extract_provenance_query_params(ast, validated.params)` preserving `WITH` + `FROM`/`JOIN`/`WHERE` positional bindings while dropping `SELECT`/`HAVING`/`LIMIT` bindings. Verified with live CTE aggregate test (`cte_agg`). |
| **AUD-04** | Low | Security / Information Hygiene | `core/structured/tools.py` (`run_validated_sql`, line 433) | **FIXED** | `DUCKDB_CONNECTION_ERROR` handler embedded raw `str(exc)` in `ToolResponse.error["message"]`, risking internal filesystem path or driver detail leakage. | Sanitized message to `f"Database connection failed ({type(exc).__name__})."`. |
| **AUD-05** | Medium | Test Coverage / Runtime Assurance | `tests/test_sql_validation.py` (`line 252`), `tests/test_duckdb_store.py` | **FIXED** | Timeout cancellation was previously tested only with a mocked `conn`, and concurrent read-only DuckDB connections were untested. | Replaced mock timeout test with `test_real_duckdb_timeout_interruption_and_concurrent_isolation` (live 3-way `transactions` join interrupted at `0.05s` alongside `3` parallel fast queries) and added `test_concurrent_read_only_connections` (`8` parallel reads). |
| **AUD-06** | High | Integration Contract Mismatch | `core/structured/tools.py` vs `origin/developer-c/llm-foundation:core/agents/tool_models.py` | **OPEN (Tracked for Div 6)** | Developer B returns `ToolResponse` dict (`source_references`, `error: dict`) and accepts kwargs (`logs_dir`, `store`, `query_text`), whereas Developer C uses Pydantic `extra="forbid"` inputs (`GetSchemaCardsInput()`, `RunValidatedSqlInput(sql)`, `SearchLogsInput(query, filters, limit)`, `QuerySqlInput(question, max_rows)`) and expects `ToolResult(evidence: list[Evidence], error: str | None, metadata: dict)`. | Keep `core/structured/tools.py` pure for structured APIs; add thin Pydantic adapter wrappers when binding to Developer C's `tool_registry.py` in Division 6. |
| **AUD-07** | High | Environment / Shared Test Discovery | `tests/test_llm_infrastructure.py` (from base commit `c4b076e`) + `.venv` | **OPEN (External / Proxy)** | `tests/test_llm_infrastructure.py` imports `pytest` and `langchain_core` at module top level; `.venv` lacks them because `pip` CLI hits PyPI proxy `HTTP 407`. Causes `unittest discover -s tests` to exit `1`. | Do not edit C's test file; document both `discover` (`1` error on C's test) and explicit Dev-B suite (`33/33` ok); align shared `.venv` offline wheels / proxy auth before Division 6 CI. |
| **AUD-08** | Medium | Shared Taxonomy Mismatch | `core/structured/*` vs `origin/developer-a` & `origin/developer-c` | **OPEN (Tracked for Div 4–6)** | `source_type` values differ across teams: A uses `"EMAIL"`/`"SLACK"`, C mocks use `"document"`/`"slack"`/`"email"`/`"sql"`/`"log"`, B uses `"sqlite_table"`/`"kv_log"`/`"jsonl_log"`/`"csv_log"`. | Document canonical mapping in `packages/contracts/source_identity.py` during cross-team alignment; emit canonical citation strings `[SQL: ...]`, `[LOG: ...]`, `[EMAIL: ...]`, `[SLACK: ...]` consistently in Division 4. |
| **AUD-09** | Medium | Citation Locator Convention (`INT-07`) | `core/structured/logs.py`, `docs/handoff.md` | **OPEN (Pending A/C Sign-Off)** | CSV files (`gifting_events.csv`, `payment_gateway.csv`) have header line `1` and first data row at physical line `2`. B tracks both `line_number` (physical) and `data_row_index` (0-based), awaiting formal A/C agreement on `[LOG: <file>:<line_number>]`. | Keep both fields on `LogRecord` and log search results; finalize citation string format before Division 6. |
| **AUD-10** | Low | Feature Completeness | `core/structured/nl2sql.py` | **OPEN (Expected)** | `_deterministic_sql_generator` covers deterministic schema/aggregate patterns only; unconstrained free-form NL queries require external LLM via `generator_fn` (no keys configured in `.env`). | Preserve `generator_fn` hook; wire Developer C's LLM client via adapter in Division 6. |
| **AUD-11** | Low | Documentation & Placeholder Debt | `docs/citation_policy.md`, `docs/architecture.md`, `docs/developer_b_workflow.md`, `packages/contracts/*` | **OPEN (Non-blocking)** | `citation_policy.md` and `packages/contracts/*` are Division 1 placeholders; `architecture.md` and `developer_b_workflow.md` reflect earlier pre-Div-2/3/GitHub-branch statuses. | Refresh shared contracts & cross-team docs during A/B/C integration (Division 6) after aligning Pydantic models. |

---

## Section E — Exact Test Results & Verification Log

All tests below were executed after all code edits using `C:\Users\GOBI KRISHNAN P\.gemini\antigravity\scratch\Developer B\.venv\Scripts\python.exe` (`Python 3.12.0`, `duckdb 2.0.1`, `sqlglot 30.36.0`). **No tests were skipped, relaxed, or mocked to replace live DuckDB behavior in Division 3.**

1. **Full Repository Auto-Discovery Check (`unittest discover`):**
   - **Command:** `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
   - **Observed Output:** `Ran 34 tests in 20.555s` — `FAILED (errors=1)` (Exit code `1`)
   - **Exact Breakdown:**
     - `33` Developer B tests passed (`tests.test_profile`, `tests.test_duckdb_store`, `tests.test_logs`, `tests.test_comms_loader`, `tests.test_sql_validation`).
     - `1` collection error in Developer C's inherited file `tests/test_llm_infrastructure.py` line 8: `ModuleNotFoundError: No module named 'pytest'`.

2. **Complete Developer B Test Suite (Post-Final-Edit Verification):**
   - **Command:** `.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation -v`
   - **Observed Output:**
     - `tests.test_profile` (`TestDatasetProfiler`): `12` passed
     - `tests.test_duckdb_store` (`TestDuckDBStoreAndSchema`): `9` passed (including live `DuckDB 2.0.1` parity, rollback, unrelated-table survival, and `test_concurrent_read_only_connections`)
     - `tests.test_logs` (`TestLogIngestion`): `3` passed (`auth_access.log`, `cloud_acl_audit.json`, `gifting_events.csv`, `moderation_audit.log`, `payment_gateway.csv`, `rtmp_ingest.log` + synthetic edge cases)
     - `tests.test_comms_loader` (`TestCommsLoader`): `2` passed (`200` emails, `650` Slack messages, `null` `thread_ts` preservation)
     - `tests.test_sql_validation`: `7` test methods passed (`TestSQLValidationSecurity`: `2` methods including `43` adversarial `subTest` cases; `TestDivision3IntegrationWithDuckDB`: `4` methods including live `test_real_duckdb_timeout_interruption_and_concurrent_isolation`, `cte_agg` provenance, repair loop, out-of-scope rejection; `TestSearchLogsTool`: `1` method)
   - **Total:** `Ran 33 tests` — **`OK`** (Exit code `0`, `0` failures, `0` skipped). Note: post-doc-edit re-run timing is verified in the final step of this review session.

3. **Dataset & Integrity Check (Post-Edit):**
   - `data/raw/mwi_dataset/`: `44` files, `10,896,280` bytes (unchanged).
   - `mwi_enterprise.db` (`?mode=ro`): `11` tables, `PRAGMA integrity_check` = `[('ok',)]`.
   - `emails/emails.json`: `200` emails across `40` threads; `slack/`: `7` channels, `60` users, `650` messages; `logs/`: `6` files; `documents/`: `30` files.

---

## Section F — Security Boundary Assessment

| Control Layer | Mechanism (`core/structured/`) | Audit Status |
| :--- | :--- | :--- |
| **Read-Only Raw Data & DB Access** | Raw SQLite opened exclusively with `?mode=ro`; DuckDB analytics queries executed with `read_only=True`. | Verified (`0` raw dataset mutations) |
| **Statement / DDL / DML Isolation** | `sqlglot 30.36.0` AST root restricted to `Select` / `Union`; recursive scan bans `Insert`, `Update`, `Delete`, `Drop`, `Create`, `Alter`, `Pragma`, `Attach`, `Detach`, `Install`, `Copy`, `Set`, `Command`, etc.; lexical check blocks `;`, comments (`--`, `/*`), and administrative keywords. | Verified (`43/43` adversarial cases blocked) |
| **External File & System Catalog Blocking** | Lexical + AST checks block `read_csv*`, `read_parquet`, string literals in `FROM`, `information_schema`, `src_sqlite.*`, and internal `_mwi_import_metadata`. | Verified |
| **Allowlist & Parameter Binding Enforcement** | Schema-derived lowercase table/column allowlists; zero `SELECT *`/`tbl.*` by default; mandatory `?` positional binding in `WHERE`/`HAVING` including `BETWEEN` and bare `Boolean`/`Literal` tautologies; `MAX_PARAMS = 100`. | Verified (hardened in `AUD-01`, `AUD-02`) |
| **Resource Limits & Timeout Cancellation** | `MAX_SQL_LENGTH = 8000`, `MAX_CTES = 3`, `MAX_JOINS = 5`, `MAX_SUBQUERIES = 3`, `ABSOLUTE_MAX_ROWS = 500`, `CROSS JOIN` banned, plus `threading.Timer` -> `conn.interrupt()` verified live on a 3-way `transactions` join at `0.05s`. | Verified live (`QUERY_TIMEOUT` without harming concurrent queries) |
| **Path & Error Sanitization** | `profile.py` sanitizes dataset root labels; `tools.py` validates `log_files` against directory traversal and omits internal exception strings (`DUCKDB_CONNECTION_ERROR`). | Verified (`AUD-04`) |

---

## Section G — Cross-Team Integration Readiness (Read-Only Inspection of A & C)

Inspection via `git show` against remote branches `origin/developer-a` and `origin/developer-c/llm-foundation` revealed exact alignment points and integration deltas that must remain untouched until Division 6 adapter wiring:

| Interface Area | Developer B (`core/structured/`) | Developer A (`origin/developer-a`) & C (`origin/developer-c/llm-foundation`) | Integration Action Needed (Division 6) |
| :--- | :--- | :--- | :--- |
| **Tool Output Envelope** | `ToolResponse` dict (`data`, `source_references: list[str]`, `provenance`, `truncation`, `execution_metadata`, `error: {"code", "message"}`) | `ToolResult` Pydantic (`data`, `evidence: list[Evidence]`, `metadata: dict`, `error: str \| None`, `mode: "mock" \| "real"`) | Add thin B->C adapter converting `source_references` + rows/provenance into C's `Evidence(evidence_id, source_type, source_id, content, citation, metadata)`. |
| **`get_schema_cards` Input** | `(store, *, query=None, tables=None, max_cards=5, sqlite_path=None)` | `GetSchemaCardsInput()` (0 parameters, `extra="forbid"`) | Adapter injects configured `store`/`sqlite_path` and passes `max_cards=11` (all cards) for zero-arg calls. |
| **`run_validated_sql` Input** | `(store, sql, params=None, ...)` | `RunValidatedSqlInput(sql: str)` (`extra="forbid"`, no `params` field) | Either extend C's model with optional `params: list[Any] \| None = None` during alignment or accept `allow_select_star` / param wiring in adapter. |
| **`search_logs` Input** | `(logs_dir, *, query_text=None, log_files=None, start_utc=None, end_utc=None, actor=None, ...)` | `SearchLogsInput(query: str, filters: dict[str, Any] \| None = None, limit: int = 50)` | Adapter maps C's `query` -> `query_text`, unpacks `filters` keys (`log_files`, `start_utc`, `end_utc`, `actor`, `creator_id`, `resource`, `status`, `tag`), and injects `logs_dir`. |
| **`query_sql` Input** | `(store, question, *, max_rows=100, ...)` | `QuerySqlInput(question: str, max_rows: int = 200)` | Directly compatible via thin adapter injecting `store` and `generator_fn` (note C default `max_rows=200` is within B's `ABSOLUTE_MAX_ROWS=500`). |
| **Comms Canonical IDs** | `EmailRecord.email_id` (`EM-xxxx`), `SlackMessage.message_id` (`SL-xxxx`) | `origin/developer-a:core/ingest/parse_text.py` uses identical `EM-xxxx` and `SL-xxxx` IDs; `chunk.py` attaches citation strings. | **Already aligned** — ready for cross-source entity & evidence correlation. |
| **Division 4 Tool Inputs** | Not yet implemented (`core/entities/` placeholder) | `ResolveEntityInput(name_or_id: str)` and `BuildTimelineInput(entity_ids: list[str], start: str \| None = None, end: str \| None = None)` | Design Division 4 functions to accept these fields seamlessly (see Section I). |

---

## Section H — Git & Project Hygiene

- **Repository Root & Branch:** `C:\Users\GOBI KRISHNAN P\.gemini\antigravity\scratch\Developer B`, active branch `developer-b` tracking `origin/developer-b`, branched from shared base `c4b076e`.
- **Existing Milestone Commits on `developer-b`:**
  1. `f7374f5` — Division 1 (`26` files: `.env.example`, `.gitignore`, `README.md`, `pyproject.toml`, `core/structured/profile.py`, `scripts/profile_dataset.py`, `docs/*`, `packages/contracts/*`, `tests/test_profile.py`, placeholders).
  2. `de2f04c` — Division 2 (`8` files: `comms_loader.py`, `duckdb_store.py`, `logs.py`, `schema.py`, `docs/division_2_final_review.md`, `tests/test_comms_loader.py`, `test_duckdb_store.py`, `test_logs.py`).
  3. `bcee2ad` — Division 3 (`7` files: `core/structured/__init__.py`, `nl2sql.py`, `tools.py`, `validate.py`, `docs/division_3_final_review.md`, `handoff.md`, `tests/test_sql_validation.py`).
- **Current Uncommitted Working-Tree Changes (Staged count = `0`, Audit Only):**
  - Modified: `core/structured/validate.py`, `core/structured/tools.py`, `tests/test_sql_validation.py`, `tests/test_duckdb_store.py`.
  - Added: `docs/comprehensive_project_review.md`.
- **`.gitignore` Verification (`git check-ignore`):** `.venv/`, `data/raw/mwi_dataset/README.md`, `data/profile/dataset_profile.json`, and `data/profile/dataset_profile_summary.md` are properly ignored; raw dataset and generated stores remain untracked and clean.

---

## Section I — Implementation-Ready Division 4 Specification

Division 4 covers **Deterministic Entity Resolution (`core/entities/resolver.py`)** and **Cross-Source UTC Chronological Timelines (`core/entities/timeline.py`)**, exposed through `resolve_entity` and `build_timeline` with full citation and ambiguity safety.

### I.1 Planned Module Layout

- `core/entities/__init__.py` — Public exports for Division 4 dataclasses, resolver, timeline builder, and tool entry points.
- `core/entities/resolver.py` — `EntityMatch`, `EntityResolutionCandidate`, `ResolvedEntityProfile`, `resolve_entity_records(...)`.
- `core/entities/timeline.py` — `TimelineEvent`, `TimelineBuildResult`, `build_entity_timeline(...)`.
- `core/structured/tools.py` — Export `resolve_entity` and `build_timeline` wrapped in `ToolResponse` (and compatible with Developer C's `ResolveEntityInput` / `BuildTimelineInput` semantics).
- `tests/test_entities.py` and `tests/test_timeline.py` — Synthetic collision/ambiguity tests + real MWI dataset integration tests.

### I.2 Deterministic Entity Resolution Rules (`resolve_entity`)

1. **Input Compatibility:** Accept `name_or_id: str` (matching Developer C's `ResolveEntityInput(name_or_id: str)`), plus injected `store: DuckDBStore`, `logs_dir: str | Path`, `emails_path`, `slack_dir`, and `limit: int = 100`.
2. **Tiered Matching (Zero Fuzzy Auto-Merging):**
   - **Tier 1 — Exact Canonical ID Match (`confidence="exact_id"`):**
     - `EMP-xxx` -> `employees.emp_id`, `channel_status.updated_by`, `fraud_overrides.analyst_id`, `incidents.owner_id`, `payouts.approved_by`, `projects.lead_emp_id`, `role_permissions.emp_id`, `slack/users.json:emp_id`, `slack/messages.json:emp_id`, `auth_access.log`, `moderation_audit.log` (`actor`).
     - `CR-xxx` -> `creators.creator_id`, `channel_status.creator_id`, `dmca_strikes.creator_id`, `fraud_overrides.creator_id`, `payouts.creator_id`, `transactions.creator_id`, `gifting_events.csv:creator_id`, `moderation_audit.log`, `rtmp_ingest.log`.
     - `AG-xxx` -> `agencies.agency_id`, `creators.agency_id`.
     - `U-xxx` -> `slack/users.json:user_id`, `slack/messages.json:user_id` (linked to `emp_id` only when 1:1 verified in `users.json`).
     - `TXN-xxxxx` / `PAY-xxxx` / `STR-xxx` / `OVR-xxx` / `INC-xxxx-xxx` / `PRJ-xx` / `VWR-xxx` -> corresponding SQLite tables, `payment_gateway.csv`, `gifting_events.csv`, `moderation_audit.log`, `rtmp_ingest.log`.
   - **Tier 2 — Normalized Exact Unique Key (`confidence="exact_unique_key"`):**
     - Lowercased email address -> `employees.email`, `agencies.contact_email`, `slack/users.json:email`, `emails/emails.json` (`sender`, `recipients`, `cc`), `auth_access.log`.
     - Lowercased creator handle -> `creators.handle`.
   - **Tier 3 — Contextual / Potentially Ambiguous Attributes (`confidence="candidate"`, `requires_corroboration=True`):**
     - Exact case-insensitive person/agency display `name` (`employees.name`, `agencies.name`, `slack/users.json:name`/`display_name`) — if `>1` distinct canonical IDs share a name, return disambiguation candidates with `ambiguity_reason` instead of merging.
     - Network IPs (`employees.workstation_ip` <-> `auth_access.log`, `cloud_acl_audit.json:actor_ip`, `moderation_audit.log`, `gifting_events.csv:viewer_ip`) — **never auto-merged**; attach shared-IP / NAT / time-overlap warning note requiring timestamp corroboration.
3. **Output Fields:** Canonical primary entity (`entity_type`, `canonical_id`, `attributes`), `linked_identifiers`, `ambiguity_warnings`, `disambiguation_candidates`, bounded `source_references` (`[SQL: ...]`, `[LOG: ...]`, `[EMAIL: ...]`, `[SLACK: ...]`), and snapshot SHA-256.

### I.3 Cross-Source UTC Chronological Timeline Rules (`build_timeline`)

1. **Input Compatibility:** Accept `entity_ids: list[str]`, optional `start: str | None = None`, `end: str | None = None` (matching Developer C's `BuildTimelineInput`), bounded `limit: int = 200` / `offset: int = 0`, plus data sources (`store`, `logs_dir`, `emails_path`, `slack_dir`).
2. **Timestamp Normalization (`parse_utc_timestamp`):**
   - Events with `valid_utc` or `normalized_to_utc` are placed in `events`, sorted deterministically by `(timestamp_utc, source_family_priority, citation_locator)` so order is 100% reproducible.
   - Events with `missing`, `ambiguous_no_tz`, or `invalid` timestamps are **never silently dropped** or guessed into UTC: records from timeless tables (`employees`, `creators`, except created/updated fields) go into `static_context`, while dated records with non-UTC/invalid timestamps go into `unparsed_or_ambiguous_events` with explicit `timestamp_status`.
3. **Source-Specific Event Extraction & Citation:**
   - **SQLite/DuckDB:** `agencies.created_at`, `channel_status.updated_at`, `dmca_strikes.issued_at`, `fraud_overrides.created_at`, `incidents.detected_at`/`notified_at`, `payouts.paid_at`, `projects.target_date`, `role_permissions.granted_at`/`revoked_at`, `transactions.created_at` -> `[SQL: <table>:<pk>]`.
   - **Logs (`iter_log_records`):** All `6` log files preserving exact 1-based physical line number -> `[LOG: <filename>:<line_number>]`.
   - **Emails (`load_emails`) & Slack (`load_slack`):** Matched by resolved `email`, `emp_id`, or `user_id` -> `[EMAIL: <email_id>]`, `[SLACK: <message_id>]` (retaining `thread_id`, `thread_ts`, `is_thread_reply`, and explicitly flagging the `8` root messages with `thread_ts=None`).
4. **Pagination & Provenance:** Enforce bounded slice (`limit`/`offset`), report `truncation` + `total_matched_events`, and emit `db_sha256` alongside every citation.

---

## Section J — Stage-Transition Verdict

**Verdict:** **READY WITH LIMITATIONS**

1. **Proceed to Division 4?** **Yes — conditioned on explicit user approval.** All Division 1–3 audit fixes are implemented and passing `33/33` tests against live `duckdb 2.0.1` and `sqlglot 30.36.0`, with verified read-only isolation on the raw MWI dataset.
2. **Stop Condition & Next Steps:**
   - **Do not** begin Division 4 edits or run `git add` / `git commit` / `git push` until the user explicitly approves staging/committing the Division 3 audit fixes and initiating Division 4 (`core/entities/`).
   - **Mandatory before Division 6 handoff:** Implement thin Pydantic `ToolResult`/`Evidence` adapters for Developer C, align `source_type` taxonomy and `INT-07` CSV line locators with A & C, wire C's LLM `generator_fn` into `nl2sql.py`, and resolve shared `.venv` dependencies (`pytest`, `pydantic`, `langchain_core`).
