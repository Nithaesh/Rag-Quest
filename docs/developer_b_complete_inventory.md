# Developer B — Complete Baseline & Symbol Inventory (Stages A & B)

**Audit Scope:** Developer B Divisions 1–5 (Read-Only Pre-Exhaustive-Testing Baseline)
**Approved Project & Git Root:** `<workspace>/Developer B`
**Audit Date:** 2026-12-02

---

## STAGE A — Git, Environment & Data Baseline

| Baseline Dimension | Verified Observed State |
| :--- | :--- |
| **Project Root & Git Root** | `<workspace>/Developer B` (no nested `.git` repositories) |
| **Active Branch & Remote** | `developer-b` tracking `origin/developer-b` (`https://github.com/Nithaesh/Rag-Quest.git`) |
| **HEAD Commit** | `bebbc61aac84b918eed691d2c8ae71b25b484463` (`bebbc61`) |
| **Commit `bebbc61` Footprint** | `28` files changed, `7173` insertions, `63` deletions |
| **Remote Divergence (`rev-list --left-right --count`)** | `0\t0` (synchronized with `origin/developer-b`) |
| **Working Tree State Before Stage G Docs** | Clean (`0` staged files, `0` modified tracked files, `0` untracked files) |
| **Python Runtime** | `.\.venv\Scripts\python.exe` — Python `3.12.0` (`duckdb==2.0.1`, `sqlglot==30.36.0`, `pip==23.2.1`) |
| **Coverage / External Test Packages in `.venv`** | `coverage` **not installed**; `pytest`, `langchain_core`, `pydantic`, `numpy`, `ruff` not installed/available offline |
| **Raw Dataset Snapshot (`data/raw/mwi_dataset/`)** | `44` files (`10,896,280` bytes total); excluded from Git via `.gitignore` |
| **SQLite Source Integrity (`mwi_enterprise.db`)** | SHA-256: `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51` (`11` tables, `3,299` rows, `22,927` cells) |
| **Most Recent Executed Gate (`steps/719/output.txt`)** | Dev B 12-module `unittest` suite: `Ran 55 tests in 145.440s — OK` (`DEV_B_ALL_EXIT=0`, `0` skipped); `unittest discover -s tests -v`: `Ran 56 tests in 128.766s — FAILED (errors=1)` (`DISCOVER_EXIT=1`, `tests/test_llm_infrastructure.py` missing `pytest`) |

---

## STAGE B — Complete Repository Inventory by Subsystem

### B.1 `core/structured/` — Developer B Divisions 1, 2 & 3 (+ Div 4 Tool Wrappers)

| Module Path | Lines | Owner | Status | Public Classes & Methods | Public Functions & Constants | Private Helpers | `__all__` / Exports | Key Imports |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| [`core/structured/__init__.py`](../core/structured/__init__.py) | `116` | Dev B | Active | — | Re-exports all structured package symbols | — | `52` symbols sorted alphabetically | All `core.structured.*` submodules |
| [`core/structured/profile.py`](../core/structured/profile.py) | `1008` | Dev B (Div 1) | Active | — | `discover_files` (L68–98), `detect_file_format` (L130–340), `profile_sqlite_database` (L538–603), `inspect_structured_file` (L658–779), `inspect_document_file` (L782–842), `profile_dataset` (L845–927), `generate_markdown_summary` (L930–995), `write_profile_outputs` (L998–1008) | `_rel_posix`, `_sanitize_root_label`, `_category_for`, `_is_mostly_text`, `_classify_json_text`, `_profile_sqlite_table`, `_discover_sqlite_relationships`, `_summarize_json_records`; regex/magic constants `_SQLITE_MAGIC`, `_ISO_UTC_PREFIX_RE`, `_ISO_DATE_LIKE_RE`, `_BRACKET_TAG_RE`, `_KV_TOKEN_RE`, `_PDF_COUNT_RE`, `_PDF_COUNT_ALT_RE`, `_PDF_PAGE_RE` | Via `__init__.py` | `csv`, `datetime`, `hashlib`, `json`, `os`, `pathlib`, `re`, `sqlite3`, `typing` |
| [`core/structured/duckdb_store.py`](../core/structured/duckdb_store.py) | `524` | Dev B (Div 2) | Active | `DuckDBUnavailableError` (L17–18), `SQLiteTableSnapshot` (L77–89), `SQLiteSourceSnapshot` (L93–107; `to_dict`), `DuckDBStore` (L201–524; `connect`, `initialize`, `import_sqlite_database`, `list_tables`, `get_import_metadata`, `fetch_rows`, `verify_sqlite_parity`, `verify_full_cell_parity`) | `is_duckdb_available` (L21–23), `compute_file_sha256` (L37–46), `sqlite_type_to_duckdb` (L62–73), `read_sqlite_source_snapshot` (L110–198) | `_require_duckdb`, `_relative_or_name`, `_quote_ident`, `DuckDBStore._ensure_sqlite_extension`, `_create_metadata_table`, `_build_create_table_sql` | Via `__init__.py` | `contextlib`, `core.structured.schema`, `dataclasses`, `datetime`, `hashlib`, `json`, `pathlib`, `re`, `sqlite3`, `typing` (`duckdb` lazy-imported) |
| [`core/structured/logs.py`](../core/structured/logs.py) | `517` | Dev B (Div 2) | Active | `LogRecord` (L22–43; `to_dict`) | `iter_log_records` (L229–479), `load_log_file` (L482–498), `load_logs_directory` (L501–517) | `_PhysicalLineTrackingIterator` (`pop_raw_block`), `_rel_or_name`, `_make_event_id`, `_parse_kv_pairs_strict`, `_parse_text_log_line`, `_detect_json_log_mode`, `_extract_timestamp_from_mapping`; regexes `_LEADING_TS_RE`, `_TAGGED_PREFIX_RE`, `_SYSLOG_PROC_RE`, `_KV_PAIR_RE` | Via `__init__.py` | `core.structured.schema`, `csv`, `dataclasses`, `hashlib`, `io`, `json`, `pathlib`, `re`, `typing` |
| [`core/structured/comms_loader.py`](../core/structured/comms_loader.py) | `357` | Dev B (Div 2) | Active | `AttachmentRef` (L15–21), `EmailRecord` (L25–44; `to_dict`), `SlackChannel` (L48–61), `SlackUser` (L65–75), `SlackMessage` (L79–103; `to_dict`) | `load_emails` (L123–211), `load_slack` (L214–357) | `_as_str_list`, `_rel_path` | Via `__init__.py` | `core.structured.schema`, `dataclasses`, `json`, `pathlib`, `typing` |
| [`core/structured/schema.py`](../core/structured/schema.py) | `557` | Dev B (Div 2 & 3) | Active | `ParsedTimestamp` (L22–28), `ColumnMetadata` (L111–119), `RelationshipMetadata` (L123–133), `SourceSchemaMetadata` (L137–149; `to_dict`), `SchemaCard` (L311–329; `to_dict`) | `parse_utc_timestamp` (L31–62), `serialize_value` (L65–102), `serialize_record` (L105–107), `inspect_sqlite_schema_metadata` (L152–290), `known_cross_source_candidates` (L293–307), `build_schema_cards_from_duckdb` (L350–450), `select_relevant_schema_cards` (L453–557) | `_derive_semantic_description`, `_ISO_UTC_Z_RE`, `_ISO_OFFSET_RE`, `_ISO_NAIVE_RE` | Via `__init__.py` | `dataclasses`, `datetime`, `decimal`, `math`, `pathlib`, `re`, `sqlite3`, `typing` |
| [`core/structured/validate.py`](../core/structured/validate.py) | `579` | Dev B (Div 3) | Active | `SQLValidationError` (L127–133), `ValidatedSQL` (L137–157; `to_dict`) | `DEFAULT_MAX_ROWS=100`, `ABSOLUTE_MAX_ROWS=500`, `MAX_SQL_LENGTH=8000`, `MAX_PARAMS=100`, `MAX_JOINS=5`, `MAX_CTES=3`, `MAX_SUBQUERIES=3`, `validate_sql` (L487–579) | `_scan_lexical_safety`, `_validate_params`, `_collect_select_aliases`, `_validate_select_tree`; `_ALLOWED_FUNC_NAMES`, `_AGGREGATE_FUNC_NAMES`, `_PROHIBITED_KEYWORD_RE` | Via `__init__.py` | `core.structured.schema`, `dataclasses`, `decimal`, `re`, `sqlglot`, `sqlglot.expressions`, `typing` |
| [`core/structured/nl2sql.py`](../core/structured/nl2sql.py) | `390` | Dev B (Div 3) | Active | `NL2SQLPlanResult` (L33–42) | `plan_and_validate_nl_sql` (L283–390) | `_allowed_schema_from_cards`, `_explicit_columns_for_table`, `_deterministic_sql_generator` (L56–268), `_attempt_deterministic_repair` (L271–280), `_ISO_DATE_RE`, `_TOP_N_RE` | Via `__init__.py` | `core.structured.schema`, `core.structured.validate`, `dataclasses`, `re`, `typing` |
| [`core/structured/tools.py`](../core/structured/tools.py) | `891` | Dev B (Div 3 & 4) | Active | `ToolResponse` (L32–46; `to_dict`) | `get_schema_cards` (L174–230), `run_validated_sql` (L233–447), `query_sql` (L450–525), `search_logs` (L528–674), `resolve_entity` (L677–766), `build_timeline` (L769–891) | `_utc_now_iso`, `_extract_db_snapshot_info`, `_extract_provenance_query_params`, `_compute_aggregate_provenance` | Via `__init__.py` | `core.entities.resolve`, `core.entities.timeline`, `core.evidence.provenance`, `core.structured.{duckdb_store,logs,nl2sql,schema,validate}`, `dataclasses`, `datetime`, `pathlib`, `threading`, `time`, `typing` |

---

### B.2 `core/entities/` — Developer B Division 4

| Module Path | Lines | Owner | Status | Public Classes & Methods | Public Functions & Constants | Private Helpers | `__all__` / Exports | Key Imports |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| [`core/entities/__init__.py`](../core/entities/__init__.py) | `27` | Dev B | Active | — | Re-exports 9 Division 4 classes/functions | — | `EntityCandidate`, `EntityResolutionResult`, `RelatedEntityLink`, `StructuredDataIndex`, `TimelineBuildResult`, `TimelineEvent`, `build_entity_timeline`, `build_structured_data_index`, `resolve_entity_records` | `core.entities.resolve`, `core.entities.timeline` |
| [`core/entities/resolve.py`](../core/entities/resolve.py) | `1587` | Dev B (Div 4) | Active | `RelatedEntityLink` (L161–173; `to_dict`), `EntityCandidate` (L177–191; `to_dict`), `EntityResolutionResult` (L195–218; `to_dict`), `StructuredDataIndex` (L222–248) | `ID_PATTERNS` / `extract_canonical_ids_from_text` (L52–63), `build_structured_data_index` (L251–448), `resolve_entity_records` (L846–1587) | `_norm_str`, `_norm_email`, `_norm_handle`, `_dedup_refs`, `_extract_tokens_from_log`, `_build_employee_related`, `_build_creator_related`, `_resolve_slack_user`, `_resolve_record_id`, `_COMBINED_ID_RE`, `_PREFIX_TO_KIND`, `_EMAIL_RE`, `_IPV4_RE` | Via `__init__.py` (`extract_canonical_ids_from_text` not in `__all__`) | `core.structured.comms_loader`, `core.structured.duckdb_store`, `core.structured.logs`, `core.structured.schema`, `dataclasses`, `pathlib`, `re`, `typing` |
| [`core/entities/timeline.py`](../core/entities/timeline.py) | `841` | Dev B (Div 4) | Active | `TimelineEvent` (L29–51; `to_dict`), `TimelineBuildResult` (L55–97; `to_dict`) | `build_entity_timeline` (L189–841) | `_SOURCE_PRIORITY`, `_LOG_EVENT_TS_KEYS`, `_check_log_timestamp_conflicts`, `_parse_filter_bound`, `_make_sql_event` | Via `__init__.py` | `core.entities.resolve`, `core.structured.duckdb_store`, `core.structured.logs`, `core.structured.schema`, `dataclasses`, `datetime`, `pathlib`, `typing` |

---

### B.3 `core/evidence/` — Developer B Division 5

| Module Path | Lines | Owner | Status | Public Classes & Methods | Public Functions & Constants | Private Helpers | `__all__` / Exports | Key Imports |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| [`core/evidence/__init__.py`](../core/evidence/__init__.py) | `55` | Dev B | Active | — | Re-exports all 21 Division 5 symbols | — | `21` symbols across `contradictions`, `provenance`, `store`, `verify` | All `core.evidence.*` submodules |
| [`core/evidence/store.py`](../core/evidence/store.py) | `440` | Dev B (Div 5) | Active | `EvidenceRecord` (L59–105; `to_dict`, `to_c_evidence_dict`), `EvidenceStore` (L215–440; `add`, `get`, `__len__`, `list_records`, `add_from_timeline_event`, `add_from_tool_response`, `export_snapshot_json`) | `MAX_CONTENT_CHARS=4000`, `VALID_EVIDENCE_CATEGORIES`, `compute_source_evidence_id` (L31–40), `compute_derived_evidence_id` (L43–55), `make_source_evidence` (L108–157), `make_derived_evidence` (L160–212) | `_utc_now_iso`, `_bound_content` | Via `__init__.py` (minus `VALID_EVIDENCE_CATEGORIES`) | `core.evidence.provenance`, `core.structured.schema`, `dataclasses`, `datetime`, `hashlib`, `json`, `pathlib`, `typing` |
| [`core/evidence/verify.py`](../core/evidence/verify.py) | `727` | Dev B (Div 5) | Active | `LocatorVerificationResult` (L38–51; `to_dict`) | `VALID_VERIFICATION_STATUSES`, `verify_source_locator` (L563–664), `verify_structured_claims` (L667–727) | `_quote_ident`, `_verify_sql_locator`, `_verify_log_locator`, `_verify_email_locator`, `_verify_slack_locator`, `_SQL_LOC_RE`, `_LOG_LOC_RE`, `_EMAIL_LOC_RE`, `_SLACK_LOC_RE`, `_DOC_LOC_RE`, `_LOCATOR_EXTRACT_RE` | Via `__init__.py` | `core.structured.comms_loader`, `core.structured.duckdb_store`, `core.structured.logs`, `core.structured.schema`, `dataclasses`, `pathlib`, `re`, `typing` |
| [`core/evidence/provenance.py`](../core/evidence/provenance.py) | `185` | Dev B (Div 5) | Active | `DerivationProvenance` (L93–114; `to_dict`) | `sanitize_parameters` (L19–38), `sanitize_snapshot_info` (L41–55), `decimal_sum` (L58–71), `decimal_avg` (L74–89), `build_derivation_provenance` (L117–185) | `_utc_now_iso`, `_SENSITIVE_KEY_TOKENS` | Via `__init__.py` | `core.structured.schema`, `dataclasses`, `datetime`, `decimal`, `re`, `typing` |
| [`core/evidence/contradictions.py`](../core/evidence/contradictions.py) | `421` | Dev B (Div 5) | Active | `ContradictionCandidate` (L38–60; `to_dict`), `UnassessedComparison` (L64–75; `to_dict`), `ContradictionScanResult` (L79–99; `to_dict`) | `detect_contradiction_candidates` (L226–421) | `_unwrap_fields`, `_extract_subject_key`, `_is_transient_event_field_pair`, `_is_numeric_like`, `_infer_currency`, `_infer_unit`, `_normalize_comparable_value`, `_SKIP_COMPARE_FIELDS`, `_ID_LIKE_KEYS`, `_CURRENCY_FIELD_SUFFIX` | Via `__init__.py` | `core.evidence.store`, `core.structured.schema`, `dataclasses`, `decimal`, `hashlib`, `re`, `typing` |

---

### B.4 `core/llm/` & Config — Shared / Developer C Baseline (Out of Dev B Authorship)

Confirmed in commit history (`c4b076e` / `4ef1137`): untouched by Developer B. Currently **UNVERIFIED / BLOCKED** in `.venv` because `pydantic`, `pydantic_settings`, `langchain_core`, `tenacity`, `diskcache`, `yaml`, `pytest` are absent/uninstalled behind proxy `HTTP 407`.

| File Path | Lines | Owner | Status | Key Symbols / Contents |
| :--- | :---: | :--- | :--- | :--- |
| [`core/llm/__init__.py`](../core/llm/__init__.py) | `29` | Dev C / Shared | Unverified (external deps missing) | Re-exports `get_llm`, `LLMSettings`, `LLMResponseCache`, exceptions (`11` symbols in `__all__`) |
| [`core/llm/config.py`](../core/llm/config.py) | `124` | Dev C / Shared | Unverified | `ProviderCredentials`, `LLMSettings`, `load_llm_settings` |
| [`core/llm/exceptions.py`](../core/llm/exceptions.py) | `102` | Dev C / Shared | Unverified | `LLMError`, `LLMConfigurationError`, `LLMAuthenticationError`, `LLMRateLimitError`, `LLMTimeoutError`, `LLMTransientError`, `LLMUnavailableError`, `classify_provider_error` |
| [`core/llm/cache.py`](../core/llm/cache.py) | `129` | Dev C / Shared | Unverified | `LLMResponseCache`, `contains_sensitive_text`, `redact_sensitive_text` |
| [`core/llm/factory.py`](../core/llm/factory.py) | `219` | Dev C / Shared | Unverified | `ResilientChatModel`, `get_llm` |
| [`config/llm.yaml`](../config/llm.yaml) | `32` | Dev C / Shared | Active Config | Default provider (`gemini` / `groq` / `ollama`) and model configuration |
| [`scripts/llm_smoke_check.py`](../scripts/llm_smoke_check.py) | `89` | Dev C / Shared | Unverified | `main` CLI smoke check calling `core.llm` |
| [`tests/test_llm_infrastructure.py`](../tests/test_llm_infrastructure.py) | `200` | Dev C / Shared | Blocked (`DISCOVER_EXIT=1`) | `7` standalone pytest functions + `_FakeChatModel` |
| [`docs/llm_setup.md`](../docs/llm_setup.md) | `100` | Dev C / Shared | Active Doc | LLM infrastructure setup guide |

---

### B.5 Scripts, Shared Contracts, Tests & Documentation

| Category | File Path | Lines | Owner | Status | Notes / Key Contents |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **CLI Script** | [`scripts/profile_dataset.py`](../scripts/profile_dataset.py) | `43` | Dev B (Div 1) | Active | `main(argv)` wrapper for `profile_dataset` + `write_profile_outputs` (`--dataset-root`, `--output-dir`) |
| **Shared Contract** | [`packages/contracts/__init__.py`](../packages/contracts/__init__.py) | `1` | Shared / Deferred Div 6 | Placeholder | 1-line stub (`"""Shared contract placeholders."""` or empty module) |
| **Shared Contract** | [`packages/contracts/citations.py`](../packages/contracts/citations.py) | `1` | Shared / Deferred Div 6 | Placeholder | 1-line placeholder (actual citations live in `core/evidence/verify.py` + `handoff.md`) |
| **Shared Contract** | [`packages/contracts/models.py`](../packages/contracts/models.py) | `1` | Shared / Deferred Div 6 | Placeholder | 1-line placeholder (actual models live in dataclasses across `core/`) |
| **Shared Contract** | [`packages/contracts/source_identity.py`](../packages/contracts/source_identity.py) | `1` | Shared / Deferred Div 6 | Placeholder | 1-line placeholder (actual snapshot identity in `core/structured/schema.py` & `duckdb_store.py`) |
| **Tests (Dev B)** | [`tests/__init__.py`](../tests/__init__.py) | `1` | Shared/Dev B | Active (UTF-8 BOM) | Contains leading UTF-8 BOM (`U+FEFF`); package marker |
| **Tests (Dev B)** | [`tests/test_profile.py`](../tests/test_profile.py) | `348` | Dev B (Div 1) | Active (`12` tests) | `TestDatasetProfiler` (`12` methods); synthetic fixtures only (`mock=True, real_data=False`) |
| **Tests (Dev B)** | [`tests/test_duckdb_store.py`](../tests/test_duckdb_store.py) | `259` | Dev B (Div 2) | Active (`9` tests) | `TestDuckDBStoreAndSchema` (`9` methods) + `_FakeNumpyScalar`; real DB + mock/synthetic |
| **Tests (Dev B)** | [`tests/test_logs.py`](../tests/test_logs.py) | `147` | Dev B (Div 2) | Active (`3` tests) | `TestLogIngestion` (`3` methods); real 6-file log scan (`48,000` rows) + synthetic edge cases |
| **Tests (Dev B)** | [`tests/test_comms_loader.py`](../tests/test_comms_loader.py) | `136` | Dev B (Div 2) | Active (`2` tests) | `TestCommsLoader` (`2` methods); real `200` emails / `650` Slack messages + synthetic cases |
| **Tests (Dev B)** | [`tests/test_sql_validation.py`](../tests/test_sql_validation.py) | `353` | Dev B (Div 3) | Active (`7` tests, `43` subTests) | `TestSQLValidationSecurity` (`2`), `TestDivision3IntegrationWithDuckDB` (`4`), `TestSearchLogsTool` (`1`) |
| **Tests (Dev B)** | [`tests/test_entities.py`](../tests/test_entities.py) | `290` | Dev B (Div 4) | Active (`3` tests) | `TestEntityResolutionRealDataset` (`2`), `TestEntityResolutionAmbiguityAndConflicts` (`1`) |
| **Tests (Dev B)** | [`tests/test_timeline.py`](../tests/test_timeline.py) | `314` | Dev B (Div 4) | Active (`2` tests) | `TestTimelineSyntheticEdgeCases` (`1`), `TestTimelineRealDataset` (`1`) |
| **Tests (Dev B)** | [`tests/test_evidence.py`](../tests/test_evidence.py) | `1` | Dev B (Div 1) | **Legacy Placeholder** | Empty `0`-test stub (`"""Placeholder module."""`); never populated after Div 5 split tests into 4 files |
| **Tests (Dev B)** | [`tests/test_evidence_store.py`](../tests/test_evidence_store.py) | `186` | Dev B (Div 5) | Active (`2` tests) | `TestEvidenceStoreUnit` (`1`), `TestEvidenceStoreIntegrationWithDiv3And4` (`1`) |
| **Tests (Dev B)** | [`tests/test_evidence_verify.py`](../tests/test_evidence_verify.py) | `173` | Dev B (Div 5) | Active (`2` tests) | `TestLocatorVerification` (`2`); live + synthetic SQL/CSV/email/slack/doc verification |
| **Tests (Dev B)** | [`tests/test_provenance.py`](../tests/test_provenance.py) | `148` | Dev B (Div 5) | Active (`2` tests) | `TestProvenanceUnit` (`1`), `TestProvenanceIntegrationWithDivision3` (`1`) |
| **Tests (Dev B)** | [`tests/test_contradictions.py`](../tests/test_contradictions.py) | `178` | Dev B (Div 5) | Active (`2` tests) | `TestContradictionCandidates` (`2`); synthetic scenarios only (`real_data=False`) |
| **Tests (Dev B)** | [`tests/test_semantic_and_workflows.py`](../tests/test_semantic_and_workflows.py) | `437` | Dev B (Stabilisation) | Active (`9` tests) | `TestStages1To3SemanticAndParity` (`3`), `TestStages4And5SemanticPrecisionRecall` (`2`), `TestStage6CrossModuleWorkflowsAD` (`4`) |
| **Docs** | [`docs/data_dictionary.md`](../docs/data_dictionary.md) | `139` | Dev B (Div 1) | Active (Current) | Read-only baseline dictionary (`44` files, `11` tables, `3,299` rows, log/email/Slack/doc schemas) |
| **Docs** | [`docs/architecture.md`](../docs/architecture.md) | `97` | Dev B (Div 1) | **Stale Labels** | Uses pre-Div 2–5 labels (`"Proposed for a later division"`) |
| **Docs** | [`docs/developer_b_workflow.md`](../docs/developer_b_workflow.md) | `50` | Dev B (Div 1) | Partial/Stale Gate | Ownership updated, roadmap review gates remain historical baseline |
| **Docs** | [`docs/citation_policy.md`](../docs/citation_policy.md) | `3` | Shared/Dev B | **Placeholder** | `"# Citation Policy\nPlaceholder documentation."` |
| **Docs** | [`docs/division_1_final_verification.md`](../docs/division_1_final_verification.md) | `196` | Dev B | Historical Gate | Division 1 PASS WITH LIMITATIONS report |
| **Docs** | [`docs/division_1_review.md`](../docs/division_1_review.md) | `17` | Dev B | Historical Gate | Division 1 audit remediation note |
| **Docs** | [`docs/division_2_final_review.md`](../docs/division_2_final_review.md) | `122` | Dev B | Historical Gate | Division 2 PASS WITH LIMITATIONS + DuckDB 2.0.1 install report |
| **Docs** | [`docs/division_3_final_review.md`](../docs/division_3_final_review.md) | `53` | Dev B | Historical Gate | Division 3 PASS WITH LIMITATIONS report |
| **Docs** | [`docs/comprehensive_project_review.md`](../docs/comprehensive_project_review.md) | `218` | Dev B | Historical Gate | Divisions 1–3 audit & Division 4 readiness report |
| **Docs** | [`docs/division_4_review.md`](../docs/division_4_review.md) | `111` | Dev B | Historical Gate | Division 4 initial review |
| **Docs** | [`docs/division_4_final_audit.md`](../docs/division_4_final_audit.md) | `77` | Dev B | Historical Gate | Division 4 final audit |
| **Docs** | [`docs/division_5_review.md`](../docs/division_5_review.md) | `77` | Dev B | Historical Gate | Division 5 final review |
| **Docs** | [`docs/handoff.md`](../docs/handoff.md) | `104` | Dev B | Active (Div 5/Pre-6) | Updated tool/evidence contracts & Dev C mapping notes (still titled "Division 3 Checkpoint") |
| **Docs** | [`docs/developer_b_stabilisation_baseline.md`](../docs/developer_b_stabilisation_baseline.md) | `68` | Dev B | Historical Snapshot | Stage 0 baseline inventory before `bebbc61` commit |
| **Docs** | [`docs/developer_b_release_review.md`](../docs/developer_b_release_review.md) | `158` | Dev B | Active (Latest Release) | Pre-integration release review claiming release readiness for Divisions 1–5 |
| **Root** | [`README.md`](../README.md) | `89` | Dev C + B | Partially Stale | Describes `Stage 1 — Developer C LLM Infrastructure + Developer B Divisions 1–3` |

---

### B.6 Unreferenced / Indirectly Tested Public Symbols Check

Static substring scan of all `tests/test_*.py` files shows the following **public** functions, classes, or methods in Developer B production modules have `0` direct references by identifier in `tests/` (though some execute indirectly through callers):

- `core/structured/profile.py`: `discover_files`, `detect_file_format`, `profile_sqlite_database`, `inspect_structured_file`, `inspect_document_file` (called indirectly by `profile_dataset`).
- `core/evidence/store.py`: `EvidenceStore.list_records`, `EvidenceStore.add_from_timeline_event` (called indirectly by `add_from_tool_response` for `build_timeline`, not directly unit tested), `EvidenceStore.export_snapshot_json` (**never called anywhere in tests** — `0` direct or indirect test coverage observed).
- `core/evidence/provenance.py`: `sanitize_snapshot_info` (called indirectly via `store.py` & `build_derivation_provenance`).
- `core/entities/resolve.py`: `extract_canonical_ids_from_text` (not directly called in `tests/`, called indirectly inside `resolve.py` & `timeline.py`).
- Dataclass wrappers tested mainly by instantiation/attribute access rather than direct type-name reference in `tests/`: `AttachmentRef`, `EmailRecord`, `SlackChannel`, `SlackUser`, `SlackMessage`, `LogRecord`, `SQLiteTableSnapshot`, `SQLiteSourceSnapshot`, `ColumnMetadata`, `RelationshipMetadata`, `SourceSchemaMetadata`, `SchemaCard`, `ParsedTimestamp`, `ValidatedSQL`, `NL2SQLPlanResult`, `RelatedEntityLink`, `EntityCandidate`, `EntityResolutionResult`, `StructuredDataIndex`, `TimelineEvent`, `TimelineBuildResult`, `EvidenceRecord`, `LocatorVerificationResult`, `DerivationProvenance`, `UnassessedComparison`, `ContradictionScanResult`.
