# Division 1 — Exhaustive Test, Coverage & Validation Report (Batch 1)

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)
**Branch / Remote / Base Commit:** `developer-b` tracking `origin/developer-b` at `bebbc61aac84b918eed691d2c8ae71b25b484463` (`bebbc61`, confirmed present on `origin/developer-b`)
**Python & Verified Dependencies:** Python `3.12.0`, `duckdb==2.0.1`, `sqlglot==30.36.0` (`.venv`)
**Report Date:** 2026-12-02

---

## Executive Verdict

**PASS WITH LIMITATIONS**

All Division 1 functional requirements (`DIV1-01` through `DIV1-07`) passed exhaustive synthetic, adversarial, CLI, regression, and live MWI dataset verification after resolving **5 verified defects (`DEF-DIV1-01` through `DEF-DIV1-05`)** strictly within [`core/structured/profile.py`](../core/structured/profile.py) and [`scripts/profile_dataset.py`](../scripts/profile_dataset.py) (zero changes to Divisions 2–5 production modules). The full Developer B suite passed **`61/61`** tests (`0` failures, `0` skipped, `EXIT_CODE=0`). Explicit limitations remain on environment/OS-constrained checks: Windows `os.symlink` creation (`[WinError 1314]` client privilege missing), lack of branch-coverage instrumentation (`coverage` package not installed offline; stdlib `sys.monitoring` used for line coverage), and `unittest discover` exit code `1` caused solely by Developer C's untouched [`tests/test_llm_infrastructure.py`](../tests/test_llm_infrastructure.py) missing `pytest`.

---

## 1. Stage 1 — Reproducible Baseline Execution

Executed prior to any edits inside Batch 1 using the exact documented command:
```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v
```
- **Start (UTC):** `2026-12-02T15:21:03.8669298Z`
- **Finish (UTC):** `2026-12-02T15:22:31.8909671Z` (`86.510s`)
- **Result:** `Ran 55 tests in 86.510s — OK` (`55` passed, `0` failed, `0` errors, `0` skipped, `EXIT_CODE=0`), reproducing `steps/719/output.txt` cleanly.

---

## 2. Stage 2 — Production Coverage Audit (Pre-Fix & Division 1 Post-Fix)

Because third-party `coverage` is not installed offline in `.venv`, executable line coverage was measured using Python 3.12 stdlib `sys.monitoring.COVERAGE_ID` (`LINE` events) + `dis.findlinestarts` + `ast`, strictly excluding `tests/`, generated files, and Developer C's `core/llm/`.

### 2.1 Pre-Fix Full Developer B Suite (`55` tests, `core/structured/`, `core/entities/`, `core/evidence/`)

- **Grand Total:** **`6,032 / 7,364` executable lines (`81.91%`)**, `1,332` unexecuted lines.

| Module | Executed / Executable | Line % | Missed Lines | Public Fn/Method Calls |
| :--- | :---: | :---: | :---: | :---: |
| `core/structured/__init__.py` | `10 / 10` | `100.0%` | `0` | `—` |
| `core/structured/profile.py` | `722 / 837` | `86.3%` | `115` | `8 / 8` |
| `core/structured/duckdb_store.py` | `361 / 401` | `90.0%` | `40` | `13 / 14` (`SQLiteSourceSnapshot.to_dict` uncalled) |
| `core/structured/logs.py` | `360 / 453` | `79.5%` | `93` | `4 / 4` |
| `core/structured/comms_loader.py` | `282 / 295` | `95.6%` | `13` | `4 / 4` |
| `core/structured/schema.py` | `421 / 445` | `94.6%` | `24` | `8 / 9` (`SourceSchemaMetadata.to_dict` uncalled) |
| `core/structured/validate.py` | `331 / 401` | `82.5%` | `70` | `3 / 3` |
| `core/structured/nl2sql.py` | `224 / 290` | `77.2%` | `66` | `1 / 1` |
| `core/structured/tools.py` | `585 / 762` | `76.8%` | `177` | `7 / 7` |
| `core/entities/__init__.py` | `4 / 4` | `100.0%` | `0` | `—` |
| `core/entities/resolve.py` | `967 / 1366` | `70.8%` | `399` | `6 / 6` |
| `core/entities/timeline.py` | `613 / 677` | `90.5%` | `64` | `3 / 3` |
| `core/evidence/__init__.py` | `6 / 6` | `100.0%` | `0` | `—` |
| `core/evidence/store.py` | `329 / 359` | `91.6%` | `30` | `13 / 14` (`EvidenceStore.export_snapshot_json` uncalled) |
| `core/evidence/verify.py` | `403 / 587` | `68.7%` | `184` | `3 / 3` |
| `core/evidence/provenance.py` | `136 / 146` | `93.2%` | `10` | `5 / 6` (`DerivationProvenance.to_dict` uncalled) |
| `core/evidence/contradictions.py` | `278 / 325` | `85.5%` | `47` | `1 / 4` (3 `.to_dict()` helpers uncalled) |

### 2.2 Division 1 Post-Fix Coverage (`tests.test_profile`, `18` tests)

- [`core/structured/profile.py`](../core/structured/profile.py): **`953 / 1061` lines (`89.8%`)** (up from `86.3%`).
- [`scripts/profile_dataset.py`](../scripts/profile_dataset.py): **`34 / 36` lines (`94.4%`)** (only `sys.path.insert` when already present and `__main__` entrypoint line).
- **Coverage Limitation:** `sys.monitoring` measures **line execution**, not **branch coverage** or assertion adequacy; remaining unexecuted lines in `profile.py` are defensive `OSError` / `stat()` / compressed-PDF fallback handlers and cross-drive relative-path fallback.

---

## 3. Stage 3 & 4 — Division 1 Requirement Coverage & Validation Results

| Req ID | Requirement Area | Classification | Verification Test Cases & Evidence |
| :--- | :--- | :--- | :--- |
| `DIV1-01` | Area A: Recursive File Discovery (empty/nested/missing/hidden/0-byte/unreadable/duplicate filenames/unexpected ext/`220+` file tree) | **`PASS`** | `test_area_a_file_discovery_tree_duplicates_hidden_and_root_errors`, `test_missing_dataset_root_raises`, `test_missing_expected_directories_and_empty_directory`, `test_empty_file_and_unknown_extension`, `test_unreadable_file_handled_without_stopping` |
| `DIV1-01S` | Area A Subcheck: Symlink Discovery (`os.symlink`) | **`NOT TESTED`** (OS env constraint) | Symlink creation skipped cleanly in test under Windows privilege restriction (`[WinError 1314] A required privilege is not held by the client`). |
| `DIV1-02` | Area B: Format Detection & Structure Inspection (JSON array/JSONL/pretty object/scalar/whitespace, CSV quoted delimiters/escaped quotes/multiline fields/mid-file corruptions, UTF-8 BOM, invalid UTF-8, binary, ZIP/DOCX/PDF/extension mismatches) | **`PASS`** | `test_area_b_format_detection_bom_csv_edges_and_mismatches`, `test_malformed_json_jsonl_and_json_array`, `test_unexpected_encoding_in_json_and_log_isolated` |
| `DIV1-03` | Area C: SQLite Profiling (nulls, duplicates, no PK, composite PK, FK violations `PRAGMA foreign_key_check`, empty DB/table, mixed types, `2500`-row table, unusual quoted/reserved names, corrupt DB) vs independent SQLite queries | **`PASS`** | `test_area_c_and_d_sqlite_fk_violations_unusual_names_large_and_relationships`, `test_sqlite_multiple_tables_no_pk_composite_pk_and_duplicates`, `test_sqlite_nullable_pk_duplicates_and_corrupt_file_isolation`, `test_sqlite_single_null_pk_and_partial_bad_timestamp` |
| `DIV1-04` | Area D: Relationship Detection (declared FKs, empirical FKs, partial overlap, 0-overlap/all-NULL rejection, type mismatch guard, composite PK matching) | **`PASS`** | `test_area_c_and_d_sqlite_fk_violations_unusual_names_large_and_relationships` (verified `zero_overlap`/`all_null_fk` rejected, `TEXT` vs `INTEGER` coercion kept `candidate`, composite PK `comp_children -> comp_parents` detected) |
| `DIV1-05` | Area E: Timestamp Profiling (UTC `Z`, `+05:30`/`-04:00` offsets, naive timezone ambiguity, date-only ambiguity, missing, calendar-invalid `2026-02-30T25:99:99Z`, mixed formats, non-timestamp `updated_by` exclusion) | **`PASS`** | `test_area_e_timestamps_offsets_naive_date_only_calendar_invalid_and_updated_by`, `test_incomplete_and_invalid_timestamps_reported` |
| `DIV1-06` | Area F & G: Fault Isolation on Corrupted File Copies, Determinism, Sanitized Root/Zero PII & CLI `main(argv)` Error/Path Handling | **`PASS`** | `test_area_f_and_g_fault_isolation_and_cli_entrypoints`, `test_paths_with_spaces_source_unchanged_and_no_sensitive_values_in_summary`, `test_dataset_root_label_sanitized_and_deterministic` |
| `DIV1-07` | Stage 4: Live MWI Dataset Parity & Independent SQLite / Filesystem Verification | **`PASS`** | `test_stage4_live_mwi_dataset_independent_ground_truth_and_immutability` (`44` files, `10,896,280` bytes, `11` tables, `3,299` rows, `0` mismatches against raw `sqlite3`, `12` declared + `5` empirical relationships, `1` warning on `slack/messages.json:thread_ts`) |

---

## 4. Stage 5 — Defects Found and Fixed During Batch 1

1. **`DEF-DIV1-01` (Medium — UTF-8 BOM broke JSON/JSONL parsing and corrupted CSV header names):**
   - *Reproduction:* `.json`, `.jsonl`, `.csv` files prefixed with UTF-8 BOM `\xef\xbb\xbf`.
   - *Expected vs Actual:* BOM should strip cleanly; actual code read with `encoding="utf-8"`, classifying BOM JSON/JSONL as `malformed_json` and prefixing `\ufeff` onto CSV column names (`'\ufefftimestamp_utc'`).
   - *Root Cause & Fix:* Switched text reads in `detect_file_format`, `inspect_structured_file`, `inspect_document_file`, and `_is_mostly_text` in [`core/structured/profile.py`](../core/structured/profile.py) to `encoding="utf-8-sig"`.
   - *Regression Test:* `test_area_b_format_detection_bom_csv_edges_and_mismatches`.

2. **`DEF-DIV1-02` (Medium — Corrupt SQLite body / post-header CSV errors left stale `parseable=True` in `inventory`):**
   - *Reproduction:* SQLite file with valid 16-byte magic header + invalid body bytes, or CSV with valid line 1 header + binary NUL / invalid UTF-8 bytes on line 2.
   - *Expected vs Actual:* Corrupt files must report `parseable=False` (and `corrupt_sqlite` / `malformed_csv` / `encoding_error_csv` in `inventory` & `summary`); previously `inventory` kept `sqlite`/`csv` with `parseable=True` and omitted `corrupt_sqlite` from `unreadable_files`.
   - *Root Cause & Fix:* Added NUL-byte guard + full-stream CSV verification in `detect_file_format`, DOCX XML stream open check, and post-inspection `inventory`/`format_counts`/`unreadable_files` synchronization in `profile_dataset`.
   - *Regression Test:* `test_area_b_format_detection_bom_csv_edges_and_mismatches`.

3. **`DEF-DIV1-03` (Medium — Relationship detection emitted 0-overlap/all-NULL false candidates, promoted SQLite type coercions to `empirical`, and skipped composite PK links):**
   - *Reproduction:* Tables with `NULL`-only FK column (`matched=0, non_null=0`), disjoint values (`matched=0`), `TEXT` vs `INTEGER` coercion (`'1' == 1`), and undeclared composite PK joins.
   - *Expected vs Actual:* 0-overlap/all-NULL columns should not emit join candidates; type mismatches should not be promoted to `empirical`; composite PK joins should be checked.
   - *Root Cause & Fix:* Added `non_null == 0` / `matched == 0` filtering, `_sql_type_family` compatibility check (`type_compatible=False` stays `candidate`), and composite-PK relationship matching in `_discover_sqlite_relationships`.
   - *Regression Test:* `test_area_c_and_d_sqlite_fk_violations_unusual_names_large_and_relationships`.

4. **`DEF-DIV1-04` (High — Timestamp profiling rejected valid ISO offsets, accepted calendar-invalid dates, ignored timezone ambiguity on naive timestamps, and misclassified `channel_status.updated_by`):**
   - *Reproduction:* Inputs containing `+05:30` / `-04:00` offsets, naive `2026-07-01T10:00:00`, date-only `2026-07-01`, calendar-invalid `2026-02-30T25:99:99Z`, and actor column `channel_status.updated_by` (containing substring `"date"`).
   - *Expected vs Actual:* Valid offsets should sort chronologically by UTC instant; calendar-invalid dates must fail; naive/date-only values must warn about timezone/granularity ambiguity without inventing UTC; `updated_by` must not trigger false timestamp warnings.
   - *Root Cause & Fix:* Replaced `_ISO_DATE_LIKE_RE` with `_is_timestamp_field_name`, `_classify_iso_timestamp` (`datetime.fromisoformat`/`strptime` + TZ check), and unified `_summarize_timestamp_stats` across SQLite, JSON, CSV, and `.log` inspection.
   - *Regression Test:* `test_area_e_timestamps_offsets_naive_date_only_calendar_invalid_and_updated_by`, `test_stage4_live_mwi_dataset_independent_ground_truth_and_immutability`.

5. **`DEF-DIV1-05` (Low — CLI `scripts/profile_dataset.py` leaked raw Python tracebacks on invalid paths / unwritable output paths):**
   - *Reproduction:* Calling `main(["--dataset-root", "missing"])` or `--output-dir` pointing to an existing file.
   - *Expected vs Actual:* Concise stderr error message and exit code `1` instead of raw unhandled stack traces.
   - *Root Cause & Fix:* Wrapped `profile_dataset` + `write_profile_outputs` in [`scripts/profile_dataset.py`](../scripts/profile_dataset.py) `main(argv)`.
   - *Regression Test:* `test_area_f_and_g_fault_isolation_and_cli_entrypoints`.

---

## 5. Immutability, Remaining Risks & Full Regression Result

- **Raw SQLite Immutability (`data/raw/mwi_dataset/database/mwi_enterprise.db`):**
  - **Verified SHA-256:** `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51` (unchanged).
- **Files Modified / Added in Batch 1 (strictly Division 1 scope):**
  - Modified: [`core/structured/profile.py`](../core/structured/profile.py), [`scripts/profile_dataset.py`](../scripts/profile_dataset.py), [`tests/test_profile.py`](../tests/test_profile.py).
  - Created: [`docs/division_1_exhaustive_test_report.md`](../docs/division_1_exhaustive_test_report.md).
  - Untouched audit docs from prior read-only stage: `docs/developer_b_{complete_inventory,requirement_coverage_matrix,test_gap_analysis,cross_module_dataflow}.md`.
  - Divisions 2–5 production modules (`duckdb_store.py`, `logs.py`, `comms_loader.py`, `schema.py`, `validate.py`, `nl2sql.py`, `tools.py`, `core/entities/*`, `core/evidence/*`): **0 changes**.
- **Final Post-Fix Test Runs:**
  - **Division 1 suite (`tests.test_profile`):** **`18/18` passed (`1.997s`, `EXIT_CODE=0`)**.
  - **Complete Developer B 12-module regression suite (`tests.test_profile ... tests.test_semantic_and_workflows`):** **`61/61` passed (`89.887s`, `EXIT_CODE=0`, `0` skipped)**.
  - **Full Repository Discovery (`unittest discover -s tests -v`):** **`Ran 62 tests in 72.146s — FAILED (errors=1)` (`DISCOVER_EXIT=1`)** — all `61` Developer B tests passed; `1` import error on Developer C's untouched `tests/test_llm_infrastructure.py` (`ModuleNotFoundError: No module named 'pytest'`).
- **Remaining Risks:**
  1. Symlink traversal on Windows hosts lacking symlink creation privilege was not runtime-verified (`NOT TESTED` under `[WinError 1314]`).
  2. Branch coverage percentage could not be instrumented dynamically (`coverage` package unavailable offline); exception-only `OSError` / `stat()` fallbacks rely on inspection and targeted `mock` paths (`unreadable_file`).
  3. Divisions 2–5 exhaustive validation has not yet started (scoped to subsequent batches).
