# Developer B — Cross-Module Dataflow & Contract Mapping (Stage E)

**Scope:** End-to-End Flow Across Divisions 1–5 and Provisional Division 6 Integration Boundary
**Verified Baseline Commit:** `bebbc61` on `developer-b`

---

## E.1 End-to-End Architecture & Dataflow Diagram

```mermaid
flowchart TD
    RAW["Raw MWI Dataset (data/raw/mwi_dataset: 44 files, 10,896,280 bytes)"] --> DIV1["Div 1: profile_dataset / write_profile_outputs (profile.py)"]
    RAW -->|"SQLite ?mode=ro"| SNAP["Div 2: read_sqlite_source_snapshot (duckdb_store.py)"]
    SNAP -->|"Atomic Tx + mwi_duckdb_import_meta"| DUCK["Div 2: DuckDBStore (11 tables, 3,299 rows, 22,927 cells)"]
    RAW -->|"Streaming + physical line tracking"| LOGS["Div 2: iter_log_records / load_logs_directory (logs.py)"]
    RAW -->|"JSON + attachment path safety"| COMMS["Div 2: load_emails / load_slack (comms_loader.py)"]

    DUCK -->|"Metadata + PK/FK + join hints"| CARDS["Div 3: build_schema_cards_from_duckdb (schema.py)"]
    CARDS -->|"Keyword subset selection"| NL2["Div 3: plan_and_validate_nl_sql (nl2sql.py)"]
    NL2 -->|"Lexical + sqlglot AST + allowlist + params"| VAL["Div 3: validate_sql (validate.py)"]
    VAL -->|"ValidatedSQL + DuckDB read_only=True + interrupt timeout"| TOOLS["Div 3/4 Tool Facade (tools.py -> ToolResponse)"]
    LOGS -->|"Structured/prose search + line locators"| TOOLS

    DUCK -->|"Tier 1-3 Index"| IDX["Div 4: build_structured_data_index (resolve.py)"]
    LOGS -->|"Regex IDs / Emails / IPs"| IDX
    COMMS -->|"Emails + Slack users/msgs"| IDX
    IDX -->|"Canonical + Verified + Weak Candidates"| RES["Div 4: resolve_entity_records -> EntityResolutionResult"]
    IDX -->|"UTC + Missing/Ambiguous/Invalid Events"| TL["Div 4: build_entity_timeline -> TimelineBuildResult"]
    RES --> TOOLS
    TL --> TOOLS

    TOOLS -->|"ToolResponse (rows, refs, provenance, snapshot)"| EVSTORE["Div 5: EvidenceStore (store.py -> EV-SRC / EV-QRY / EV-AGG)"]
    TL -->|"TimelineEvent (with source_locator & provenance)"| EVSTORE
    EVSTORE -->|"original_locator [SQL/LOG/EMAIL/SLACK]"| VER["Div 5: verify_source_locator / verify_structured_claims (verify.py)"]
    DUCK --> VER
    LOGS --> VER
    COMMS --> VER
    TOOLS -->|"exact_sql + params + Decimal + snapshot"| PROV["Div 5: build_derivation_provenance (provenance.py)"]
    EVSTORE -->|"Explicit evidence_ids pool (adjudicated=False)"| CONTRA["Div 5: detect_contradiction_candidates (contradictions.py)"]

    TOOLS -.->|"Div 6 Deferred Adapter (ToolResponse -> ToolResult)"| DEVC["Developer C Agent Runtime (unverified)"]
    EVSTORE -.->|"to_c_evidence_dict() (Evidence projection)"| DEVC
    VER -.->|"[DOC: ...] returns unsupported (owner=developer-a)"| DEVA["Developer A Document Retriever (unverified)"]
```

---

## E.2 Boundary-by-Boundary Contract & Transformation Audit

| Stage Boundary | Producer (`file:symbol`) | Consumer (`file:symbol`) | Payload / Schema Transition | Verified Guarantee | Implicit Cross-Module Assumption / Potential Gap |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1 -> Disk/Reports** | `core/structured/profile.py:profile_dataset` | `scripts/profile_dataset.py:main` -> `write_profile_outputs` | Raw `44` files -> `dataset_profile.json` + `dataset_profile_summary.md` | `?mode=ro` SQLite read; `UnicodeDecodeError` / unreadable files isolated without aborting | CLI `profile_dataset.py` is unverified by unit tests; relies strictly on `profile_dataset` contract. |
| **Raw DB -> DuckDB** | `core/structured/duckdb_store.py:read_sqlite_source_snapshot` | `core/structured/duckdb_store.py:DuckDBStore.import_sqlite_database` | `sqlite3` `11` tables -> `SQLiteSourceSnapshot` -> DuckDB tables + `mwi_duckdb_import_meta` | Atomic transaction rollback on error; full `22,927`-cell parity verified; SHA-256 recorded | DuckDB filename/schema names are quoted with double quotes (`_quote_ident`); `DuckDBStore` must not drop unrelated non-SQLite DuckDB tables. |
| **DuckDB/SQLite -> Schema Cards** | `DuckDBStore` + `core/structured/schema.py:inspect_sqlite_schema_metadata` | `core/structured/schema.py:build_schema_cards_from_duckdb` -> `select_relevant_schema_cards` | Physical table/column/FK metadata -> bounded `SchemaCard` list | Keeps exact lowercase table/column allowlists & `source_db_sha256` | When `sqlite_path` is omitted, inferred FK relationships depend on `known_cross_source_candidates` + DuckDB table metadata (`get_import_metadata`). |
| **Question + Cards -> SQL Plan** | `core/structured/nl2sql.py:plan_and_validate_nl_sql` | `core/structured/validate.py:validate_sql` | `(question, SchemaCard[])` -> `(sql, params)` -> `ValidatedSQL` | Rule-based planner uses `?` placeholders; max `2` repairs; lexical + `sqlglot` AST checks | `_attempt_deterministic_repair` ONLY rewrites `SELECT *` when `len(selected_cards) == 1`; any multi-table `SELECT *` or complex semantic failure fails cleanly with `clarification_needed=True`. |
| **ValidatedSQL -> Tool Execution** | `validate_sql` | `core/structured/tools.py:run_validated_sql`, `query_sql` | `ValidatedSQL` -> DuckDB `read_only=True` query + timeout (`conn.interrupt()`) -> `ToolResponse` | Single-table PK rows emit `[SQL: <table>:<pk>]`; aggregates set `source_references=[]` & populate `aggregate_provenance` | `tools.py` expects single-table `primary_key` column names present inside selected `rows` to emit `[SQL: table:pk]`; if projection omits PK columns on a detail query, row locators cannot be synthesized. |
| **SQL Rows -> Derivation Provenance** | `run_validated_sql` (`_compute_aggregate_provenance`) | `core/evidence/provenance.py:build_derivation_provenance` | Raw SQL + params + rows + contributing PK query -> `DerivationProvenance` | `decimal_sum`, `decimal_avg`, `sanitize_parameters`, `sanitize_snapshot_info` | `_compute_aggregate_provenance` runs an extra contributing-PK SQL query for keys up to `keys_limit` (`100` default); if the SQL statement uses complex aliases/CTEs where key extraction isn't applicable, falls back conservatively without fabricating keys. |
| **Logs & Comms -> Entity Index** | `logs.py:iter_log_records`, `comms_loader.py:{load_emails,load_slack}`, `DuckDBStore` | `core/entities/resolve.py:build_structured_data_index` | `11` DuckDB tables + `48,000` logs + `200` emails + `650` Slack msgs -> `StructuredDataIndex` | Deterministic regex IDs (`12` prefixes, `9,279` IDs) + exact unique emails/handles/names/IPs | `logs.py` locator format `[LOG: <file>:<line>]` and Slack `[SLACK: SL-xxxx]` / `[EMAIL: EM-xxxx]` format must remain strictly synchronized with `verify.py` regexes (`_LOG_LOC_RE`, `_SLACK_LOC_RE`, `_EMAIL_LOC_RE`). |
| **Entity Index -> Timelines** | `resolve.py:resolve_entity_records` + `StructuredDataIndex` | `core/entities/timeline.py:build_entity_timeline` -> `tools.py:build_timeline` | Resolved target IDs (+ optional candidate links) -> `TimelineBuildResult` (`events` vs `unparsed_or_ambiguous_events`) | UTC normalization; `_SOURCE_PRIORITY` (`email < slack < sql < log`) tie-break; naive/invalid/conflicting timestamps separated; `8` `null` `thread_ts` retained | Time bounds (`start`, `end`) filter parsed chronological events cleanly, while unparsed/ambiguous events remain in `unparsed_or_ambiguous_events` separately (`total_unparsed_or_ambiguous`). |
| **Tools & Timelines -> Evidence Store** | `ToolResponse` (`query_sql`, `run_validated_sql`, `search_logs`, `build_timeline`) or `TimelineEvent` | `core/evidence/store.py:EvidenceStore` (`add_from_tool_response`, `add_from_timeline_event`) | Envelopes / Events -> `EV-SRC-*`, `EV-QRY-*`, `EV-AGG-*` (`EvidenceRecord`, bounded `4000` chars) | Idempotent hash IDs; `derived_*` cannot fake `original_locator`; `add` merges entity links without mutating core source text | **Silent no-op edge:** `add_from_tool_response` only handles `run_validated_sql`, `query_sql`, `search_logs`, `build_timeline` — calling it on `get_schema_cards` or `resolve_entity` returns `{"inserted_ids": [], "duplicate_ids": []}` with no `skipped_reason`. |
| **Evidence Store -> Locator Verification** | `EvidenceRecord.original_locator` or free-form claims | `core/evidence/verify.py:{verify_source_locator, verify_structured_claims}` | Locator string -> `LocatorVerificationResult` (`verified`, `not_found`, `malformed`, `unsupported`, `ambiguous`, `source_unavailable`, `verification_error`) | Independently re-queries DuckDB (`?` bound PK lookup for single & `|` composite PKs), reads raw log physical lines (CSV header line `1` rejected), reads emails/Slack JSONs; `[DOC: ...]` returns `unsupported` | **Naming/Boundary Coupling:** `[SQL: table:pk1|pk2]` assumes PK values themselves do not contain unescaped `|`; `[LOG: file:line]` CSV line numbering (`header=1, first data row=2`) is provisional (`INT-07`) and assumes no `\r`-only quirks outside Python `csv` / physical line tracker. |
| **Evidence Store -> Contradiction Candidates** | `EvidenceStore` (`list` of explicit `evidence_ids`) | `core/evidence/contradictions.py:detect_contradiction_candidates` | Filtered `EvidenceRecord` pairs with shared `subject_key` -> `ContradictionScanResult` (`adjudicated=False`) | Excludes derived vs source conflicts (`derived_vs_source_incompatible`), checks `_CURRENCY_FIELD_SUFFIX` / unit compatibility (`UnassessedComparison`), ignores transient sequence log events & ID keys | If records in `EvidenceStore` lack extractable subject keys (`_extract_subject_key`) or use differing attribute key names for the same semantic field across sources (e.g., `status` vs `account_state`), cross-source contradictions will not be paired deterministically without alias mapping. |
| **Developer B -> Dev A / C (Deferred Div 6)** | `ToolResponse`, `EvidenceRecord.to_c_evidence_dict()` | Developer C Pydantic `ToolResult` / `Evidence` / `extra="forbid"` inputs | Dict envelopes & JSON payloads -> C typed models; `[DOC: ...]` delegated to A | Signatures aligned with `handoff.md` (`ResolveEntityInput`, `BuildTimelineInput`, `VerifyClaimsInput`) | **Deferred:** `pydantic` not installed in `.venv`; `packages/contracts/*` empty; injection of local `store`, `logs_dir`, `emails_dir`, `slack_dir` must be wrapped by a Division 6 service/container adapter before LangGraph agents invoke tools. |

---

## E.3 Critical Cross-Module Invariants & Information-Loss / Silent-Failure Watchpoints

1. **Snapshot Identity Continuity (`source_db_sha256`):** Computed once on raw SQLite bytes (`mwi_enterprise.db`), stored inside DuckDB's `mwi_duckdb_import_meta`, surfaced inside `SchemaCard`, `ToolResponse.execution_metadata` / `provenance`, `DerivationProvenance`, and `EvidenceRecord.snapshot`. Breaking or stale DuckDB files must fail or refresh atomically rather than mixing snapshots.
2. **Aggregate vs Source Row Integrity (`original_locator = None`):** `tools.py` sets `source_references = []` for SQL aggregates; `make_derived_evidence` enforces `original_locator = None`; `contradictions.py` refuses comparing derived aggregate summaries against source records (`derived_vs_source_incompatible`).
3. **Physical Line Offset Coupling (`INT-07`):** `profile.py`, `logs.py`, `timeline.py`, and `verify.py` all share the convention that CSV physical line `1` is the header (rejected for evidence locators in `verify.py`) and first data record starts at physical line `2` (spanning `physical_line_start..physical_line_end` on multiline CSV records). Any change for Developer A/C alignment must update `logs.py`, `verify.py`, `test_logs.py`, `test_evidence_verify.py`, and `handoff.md` together.
4. **Silent Partial Extraction Risks to Monitor During Exhaustive Testing:**
   - Detail SQL queries whose `SELECT` list omits primary-key column(s) succeed in `run_validated_sql` with empty `source_references` (explicitly documented, not fabricated, yet yields no `EV-SRC-*` rows in `EvidenceStore.add_from_tool_response`).
   - `EvidenceStore.add_from_tool_response` returns empty `inserted_ids` cleanly (without raising) for non-evidence tools (`get_schema_cards`, `resolve_entity`).
   - `TimelineBuildResult` bounds both chronological and unparsed arrays; callers consuming truncated timelines into `EvidenceStore` only ingest the returned page unless paginating (`offset`, `limit`).
