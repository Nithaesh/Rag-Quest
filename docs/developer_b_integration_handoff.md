# Developer B — Integration Handoff Guide

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)
**Owner:** Developer B (`Structured & Cross-Source Intelligence`)
**Branch / Baseline:** `developer-b` (`origin/developer-b` at `https://github.com/Nithaesh/Rag-Quest.git`)
**Current Verification Status:** Exhaustive Testing Batches 1–5 completed across Divisions 1–5 (**`PASS WITH LIMITATIONS`**); complete Developer B 12-module regression suite passing **`71/71`** (`0` skipped, `0` failed); A/B/C Division 6 integration **UNVERIFIED**.

---

## 1. Developer B Scope & Ownership

Developer B owns **Structured and Cross-Source Intelligence**:
- Read-only multi-format dataset profiling and data dictionary generation (`Division 1`)
- Transactional SQLite-to-DuckDB analytical storage and physical-line-preserving Log, Email, and Slack ingestion (`Division 2`)
- Grounded Schema Cards, AST + allowlist SQL validation, rule-based deterministic NL-to-SQL with an external LLM `generator_fn` hook, and safe read-only SQL execution (`Division 3`)
- Deterministic 3-tier cross-source entity resolution and UTC-normalized chronological timelines (`Division 4`)
- Investigation-scoped Evidence Store, read-only source locator verification, `Decimal`-exact derivation provenance, and non-adjudicated contradiction candidate detection (`Division 5`)

**Explicit Non-Ownership:**
- Developer A owns PDF/DOCX text extraction, chunking, embeddings, vector retrieval, and `[DOC: <filename>#p<page>]` citation resolution.
- Developer C owns agent orchestration, LangGraph/LLM routing (`core/llm/*`), Pydantic `ToolResult` / `Evidence` tool registries, claim-level semantic grounding, report synthesis, and frontend UI.

---

## 2. Implemented Modules & Responsibilities

| Package / Module | Responsibility | Key Public Exports |
| :--- | :--- | :--- |
| [`core/structured/profile.py`](../core/structured/profile.py) | Read-only dataset discovery, format/encoding/BOM detection, SQLite integrity/FK/relationship profiling, ISO/timezone-ambiguity checks | `discover_files`, `detect_file_format`, `profile_sqlite_database`, `inspect_structured_file`, `inspect_document_file`, `profile_dataset`, `generate_markdown_summary`, `write_profile_outputs` |
| [`scripts/profile_dataset.py`](../scripts/profile_dataset.py) | CLI entrypoint wrapping `profile_dataset` + `write_profile_outputs` | `main(argv)` |
| [`core/structured/duckdb_store.py`](../core/structured/duckdb_store.py) | Read-only SQLite snapshot extraction, transactional DuckDB import (`mwi_duckdb_import_meta`), cell-by-cell parity | `DuckDBStore`, `DuckDBUnavailableError`, `SQLiteSourceSnapshot`, `SQLiteTableSnapshot`, `read_sqlite_source_snapshot`, `compute_file_sha256`, `is_duckdb_available`, `sqlite_type_to_duckdb` |
| [`core/structured/logs.py`](../core/structured/logs.py) | Streaming log ingestion preserving 1-based `physical_line_start`/`end` across JSONL, JSON arrays/objects, CSV (multiline), KV & syslog | `LogRecord`, `iter_log_records`, `load_log_file`, `load_logs_directory` |
| [`core/structured/comms_loader.py`](../core/structured/comms_loader.py) | Email (`emails.json` + traversal-safe attachments) and Slack (`channels.json`, `users.json`, messages incl. `null` `thread_ts`) loaders | `AttachmentRef`, `EmailRecord`, `SlackChannel`, `SlackUser`, `SlackMessage`, `load_emails`, `load_slack` |
| [`core/structured/schema.py`](../core/structured/schema.py) | UTC parser, JSON/Decimal/Bytes serializer, SQLite schema/relationship extractor, Schema Card builder & subset selector | `parse_utc_timestamp`, `serialize_value`, `serialize_record`, `SchemaCard`, `SourceSchemaMetadata`, `build_schema_cards_from_duckdb`, `select_relevant_schema_cards`, `inspect_sqlite_schema_metadata`, `known_cross_source_candidates` |
| [`core/structured/validate.py`](../core/structured/validate.py) | Lexical + `sqlglot` AST + table/column/function allowlist + `?` parameter binding + limit validator (`SELECT`/CTE only) | `validate_sql`, `ValidatedSQL`, `SQLValidationError`, `DEFAULT_MAX_ROWS=100`, `ABSOLUTE_MAX_ROWS=500`, `MAX_PARAMS=100`, `MAX_JOINS=5`, `MAX_CTES=3`, `MAX_SUBQUERIES=3` |
| [`core/structured/nl2sql.py`](../core/structured/nl2sql.py) | Bounded NL-to-SQL planner (deterministic pattern generator + external `generator_fn` hook + repair loop) | `plan_and_validate_nl_sql`, `NL2SQLPlanResult` |
| [`core/structured/tools.py`](../core/structured/tools.py) | High-level tool facade returning normalized `ToolResponse.to_dict()` envelopes | `ToolResponse`, `get_schema_cards`, `query_sql`, `run_validated_sql`, `search_logs`, `resolve_entity`, `build_timeline` |
| [`core/entities/resolve.py`](../core/entities/resolve.py) | Single-pass cross-source index (`StructuredDataIndex`) and 3-tier deterministic resolver | `build_structured_data_index`, `resolve_entity_records`, `extract_canonical_ids_from_text`, `EntityResolutionResult`, `EntityCandidate`, `RelatedEntityLink` |
| [`core/entities/timeline.py`](../core/entities/timeline.py) | Cross-source UTC chronological timeline builder with separate unparsed/ambiguous event retention | `build_entity_timeline`, `TimelineEvent`, `TimelineBuildResult` |
| [`core/evidence/store.py`](../core/evidence/store.py) | Bounded investigation `EvidenceStore` (`EV-SRC-*`, `EV-QRY-*`, `EV-AGG-*`, `MAX_CONTENT_CHARS=4000`, `to_c_evidence_dict`) | `EvidenceStore`, `EvidenceRecord`, `make_source_evidence`, `make_derived_evidence`, `compute_source_evidence_id`, `compute_derived_evidence_id` |
| [`core/evidence/verify.py`](../core/evidence/verify.py) | Independent read-only source locator verifier for `[SQL:]`, `[LOG:]`, `[EMAIL:]`, `[SLACK:]` (`[DOC:]` returns `unsupported`) | `verify_source_locator`, `verify_structured_claims`, `LocatorVerificationResult`, `VALID_VERIFICATION_STATUSES` |
| [`core/evidence/provenance.py`](../core/evidence/provenance.py) | Query/aggregate `DerivationProvenance`, secret parameter scrubbing, snapshot validation, `Decimal` sum/avg | `build_derivation_provenance`, `DerivationProvenance`, `decimal_sum`, `decimal_avg`, `sanitize_parameters`, `sanitize_snapshot_info` |
| [`core/evidence/contradictions.py`](../core/evidence/contradictions.py) | Evidence-pool-isolated non-adjudicated contradiction candidate & currency/unit incompatibility detection | `detect_contradiction_candidates`, `ContradictionScanResult`, `ContradictionCandidate`, `UnassessedComparison` |

---

## 3. Entry Points & Exact Public Signatures

```python
# Division 1 Profiling
profile_dataset(dataset_root: str | Path) -> dict[str, Any]
write_profile_outputs(profile: dict[str, Any], output_dir: str | Path) -> tuple[Path, Path]

# Division 2 Storage & Ingestion
DuckDBStore(db_path: str | Path)
  .import_sqlite_database(sqlite_path: str | Path, project_root: str | Path | None = None) -> dict[str, Any]
  .verify_full_cell_parity(sqlite_path: str | Path) -> dict[str, Any]
load_log_file(file_path: str | Path, dataset_root: str | Path | None = None) -> tuple[list[LogRecord], dict[str, Any]]
load_logs_directory(logs_dir: str | Path, dataset_root: str | Path | None = None) -> dict[str, Any]
load_emails(emails_dir: str | Path, dataset_root: str | Path | None = None) -> dict[str, Any]
load_slack(slack_dir: str | Path, dataset_root: str | Path | None = None) -> dict[str, Any]

# Division 3 & 4 Tools (return ToolResponse.to_dict())
get_schema_cards(store: DuckDBStore, *, query: str | None = None, tables: list[str] | None = None, max_cards: int = 5, sqlite_path: str | Path | None = None) -> dict[str, Any]
query_sql(store: DuckDBStore, question: str, *, max_rows: int = 100, timeout_seconds: float = 5.0, max_repairs: int = 2, generator_fn: SQLGeneratorFn | None = None, sqlite_path: str | Path | None = None) -> dict[str, Any]
run_validated_sql(store: DuckDBStore, sql: str, params: Sequence[Any] | None = None, *, max_rows: int = 100, timeout_seconds: float = 5.0, include_contributing_keys: bool = True, keys_limit: int = 100, allow_select_star: bool = False, require_bound_filters: bool = True, sqlite_path: str | Path | None = None) -> dict[str, Any]
search_logs(logs_dir: str | Path, *, query_text: str | None = None, log_files: list[str] | None = None, start_utc: str | None = None, end_utc: str | None = None, actor: str | None = None, creator_id: str | None = None, resource: str | None = None, status: str | None = None, tag: str | None = None, limit: int = 50, offset: int = 0, dataset_root: str | Path | None = None) -> dict[str, Any]
resolve_entity(name_or_id: str | None, *, store: DuckDBStore | None = None, logs_dir: str | Path | None = None, emails_dir: str | Path | None = None, slack_dir: str | Path | None = None, dataset_root: str | Path | None = None, include_log_candidates: bool = True, max_candidates: int = 25, index: StructuredDataIndex | None = None) -> dict[str, Any]
build_timeline(entity_ids: Sequence[str], *, start: str | None = None, end: str | None = None, store: DuckDBStore | None = None, logs_dir: str | Path | None = None, emails_dir: str | Path | None = None, slack_dir: str | Path | None = None, dataset_root: str | Path | None = None, include_candidate_links: bool = True, limit: int = 200, offset: int = 0, index: StructuredDataIndex | None = None) -> dict[str, Any]

# Division 5 Evidence, Verification, Provenance & Contradictions
EvidenceStore(investigation_id: str = "default")  # add, get, list_records, add_from_timeline_event, add_from_tool_response, export_snapshot_json
verify_source_locator(locator: str | None, *, store: DuckDBStore | None = None, logs_dir: str | Path | None = None, emails_dir: str | Path | None = None, slack_dir: str | Path | None = None, dataset_root: str | Path | None = None) -> LocatorVerificationResult
verify_structured_claims(claims: Sequence[Any], *, store: DuckDBStore | None = None, logs_dir: str | Path | None = None, emails_dir: str | Path | None = None, slack_dir: str | Path | None = None, dataset_root: str | Path | None = None) -> dict[str, Any]
build_derivation_provenance(...) -> DerivationProvenance
detect_contradiction_candidates(evidence_pool: EvidenceStore | Sequence[EvidenceRecord], *, evidence_ids: Sequence[str] | None = None) -> ContradictionScanResult
```

---

## 4. Input & Output Formats

- **Expected Raw Dataset Layout:** `data/raw/mwi_dataset/` containing `database/mwi_enterprise.db`, `logs/`, `emails/`, `slack/`, `documents/`. Source files are opened strictly read-only (`?mode=ro` for SQLite).
- **`ToolResponse.to_dict()` Output Envelope:** All 6 functions in `core/structured/tools.py` return `{success: bool, tool_name: str, data: dict | list | None, error: {"code": str, "message": str} | None, source_references: list[str], query_metadata: dict, truncation: dict, execution_metadata: dict, provenance: dict}`.
- **Evidence Projection (`EvidenceRecord.to_c_evidence_dict()`):** Returns `{"evidence_id", "source_type", "source_id", "content", "citation", "metadata"}` for Division 6 adapter wrapping into Developer C's Pydantic `Evidence`.

---

## 5. Dependencies & Environment Setup

- **Verified Python Runtime:** `Python 3.12.0` (compatible with `requires-python = ">=3.11"` in `pyproject.toml`).
- **Developer B Runtime Packages Installed in `.venv`:**
  - `duckdb==2.0.1`
  - `sqlglot==30.36.0`
  - Python standard library (`sqlite3`, `csv`, `json`, `decimal`, `zipfile`, `threading`, `unittest`)
- **Offline / Proxy Environment Caveat:** `pytest`, `pydantic`, `langchain*`, `numpy`, `ruff`, and `coverage` are **not installed** in the current `.venv` (corporate proxy `HTTP 407` blocks `pip`). Integration with Developer C requires a unified virtual environment with `pyproject.toml` dependencies installed.

---

## 6. How to Execute Each Subsystem

```powershell
# 1. Profile dataset read-only (writes gitignored data/profile/*)
.\.venv\Scripts\python.exe scripts\profile_dataset.py --dataset-root data\raw\mwi_dataset --output-dir data\profile

# 2. Import SQLite into DuckDB & run validated SQL / tools
.\.venv\Scripts\python.exe -c "
from core.structured import DuckDBStore, query_sql
store = DuckDBStore('data/store/mwi_analytical.duckdb')
store.import_sqlite_database('data/raw/mwi_dataset/database/mwi_enterprise.db')
print(query_sql(store, 'Show payout PAY-8001'))
"
```

*(See [`docs/developer_b_testing_guide.md`](./developer_b_testing_guide.md) for full test commands.)*

---

## 7. How Data Flows Through Developer B

1. **Reconnaissance & Storage:** `profile_dataset` inventories `data/raw/mwi_dataset/` without mutating sources -> `DuckDBStore.import_sqlite_database` atomically copies all 11 SQLite tables into DuckDB while recording `source_db_sha256` and row counts inside `_mwi_import_metadata` (`mwi_duckdb_import_meta` alias notes: physical internal metadata table is excluded from `list_tables()`). Logs (`iter_log_records`) and Emails/Slack (`load_emails`, `load_slack`) stream directly from disk with physical line numbers and attachment path-traversal guards.
2. **Schema-Grounded Querying:** `build_schema_cards_from_duckdb` builds bounded `SchemaCard` metadata -> `plan_and_validate_nl_sql` selects relevant cards, plans parameterized `?` SQL via deterministic generator or custom `generator_fn`, validates AST/allowlists/bounds via `validate_sql`, and `run_validated_sql` executes read-only with `conn.interrupt()` timeout protection.
3. **Entities & Timelines:** `build_structured_data_index` indexes SQLite tables, 6 log files, emails, and Slack once in memory -> `resolve_entity_records` applies 3 deterministic tiers (without fuzzy auto-merging) -> `build_entity_timeline` emits timezone-sorted UTC events (`_SOURCE_PRIORITY` tie-breaking) while segregating `missing`, `ambiguous_no_tz`, `invalid`, and conflicting timestamps.
4. **Evidence, Verification, Provenance & Contradictions:** `EvidenceStore` ingests `ToolResponse` or `TimelineEvent` objects into separate `EV-SRC-*` (locator required), `EV-QRY-*`, and `EV-AGG-*` (`original_locator=None`) namespaces -> `verify_source_locator` re-queries raw sources read-only -> `build_derivation_provenance` scrubs secrets and maintains `Decimal`-exact sums/averages -> `detect_contradiction_candidates` scans only the supplied `EvidenceStore`/`evidence_ids` pool, reporting non-adjudicated conflicts (`adjudicated=False`) and currency/unit mismatches (`UnassessedComparison`).

---

## 8. Known Limitations

1. **NL-to-SQL Planner:** Defaults to deterministic rule-based `_deterministic_sql_generator` (real LLM `generator_fn` not wired because `.env` has no keys and `core/llm/` deps are uninstalled in `.venv`). Single-table `SELECT *` auto-repair only applies when `len(selected_cards) == 1`.
2. **Exhaustive Coverage Closed (Batches 1–5):** `EvidenceStore.export_snapshot_json`, `list_records`, `add_from_timeline_event`, exact SQL validator `MAX_*` caps, non-empty `October 2026` aggregation (`1,269` rows / `₹5,542,757.0`), timeline pagination beyond `200`, and live MWI heterogeneous contradictions (`TXN-00013`) are verified in the `71`-test regression suite.
3. **Symlink & Branch Coverage Caveats:** `os.symlink` test is skipped on unprivileged Windows (`[WinError 1314]`), and `pytest` / `coverage` are not installed in this offline `.venv`.

---

## 9. Integration Dependencies on Developers A & C + Outstanding Team Decisions

| Dependency / Decision | Counterparty | Status | Impact if Unresolved |
| :--- | :--- | :--- | :--- |
| Wrap Dev B tools in Pydantic `extra="forbid"` inputs & `ToolResult` / `Evidence` outputs | **Developer C** | Deferred (Dev 6) | LangGraph agents cannot invoke raw `tools.py` dict envelopes directly |
| Inject `store`, `logs_dir`, `emails_dir`, `slack_dir` into tool wrappers | **Developer C** | Deferred (Dev 6) | C tool input schemas omit local filesystem/DB paths |
| Wire `get_llm()` into `query_sql(..., generator_fn=...)` | **Developer C** | Deferred (Dev 6) | Unseen NL phrasings fall back to `OUT_OF_SQL_SCHEMA_SCOPE` / clarification |
| Handle `[DOC: <filename>#p<page>]` returned as `unsupported` by `verify_source_locator` | **Developer A** | Contracted (`owner="developer-a"`) | Mixed SQL+DOC claim verification must route `[DOC:]` locators to A's retriever |
| **INT-07:** Agree on CSV physical line numbers (`1` = header, `2` = first data row) | **A + B + C** | Pending formal sign-off | CSV citations could differ by `1` line if A/C index from data row `1` |
| **INT-02 / Shared Contracts:** Populate `packages/contracts/*` and unify `source_type` enum | **A + B + C** | Placeholders intact | Separate internal schemas across A, B, and C |
