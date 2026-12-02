# Division 2 — Exhaustive Test Report (Batch 2)

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)
**Scope:** DuckDB Storage (`duckdb_store.py`), Schema Serialization & Timestamps (`schema.py`), Log Ingestion (`logs.py`), Email & Slack Loaders (`comms_loader.py`)
**Baseline Commit:** `bebbc61` (`developer-b`, 18 previously staged files preserved intact)
**Batch Verdict:** **PASS**

---

## 1. Test Objectives

Exhaustively validate Division 2 storage and ingestion across:
- SQLite-to-DuckDB atomic transactions, rollback across failure modes, repeat-import cleanup, identifier quoting (`"weird tbl"`, `"select"`, `"has\"q"`), composite PKs, empty tables, keyless nullable tables, `NULL` sort parity (`NULLS LAST`), missing DuckDB table parity errors, type mappings (`BLOB`, `BOOLEAN`, `NUMERIC -> VARCHAR`), and 8-worker concurrent `read_only=True` queries.
- Value serialization (`Decimal`, `NaN`, `Inf`, `bytes`, fake numpy scalars, `parse_utc_timestamp` timezone normalization vs `ambiguous_no_tz`).
- Log ingestion (`logs.py`) across `6` live MWI logs (`48,000` records) plus UTF-8 BOM CSV & JSONL, per-line binary UTF-8 error isolation in JSONL, multiline CSV spans, unclosed quotes, empty/header-only CSVs, and JSON array non-dict elements.
- Email/Slack ingestion (`comms_loader.py`) across `200` emails and `650` Slack messages (`8` `null` `thread_ts`) plus UTF-8 BOM, attachment path traversal (`..`, Windows backslash, `/etc/passwd`, embedded NUL `\x00`), and malformed JSON payloads.

---

## 2. Exact Commands & Results

1. **Pre-fix defect reproduction (`tests.test_duckdb_store`, `tests.test_logs`, `tests.test_comms_loader`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_duckdb_store tests.test_logs tests.test_comms_loader -v`
   - Outcome: Caught 3 reproducible failures/errors (`keyless_nulls` false cell mismatch, `load_emails` `JSONDecodeError` on UTF-8 BOM, `load_log_file` `\ufeff` CSV BOM header corruption).
2. **Post-fix Division 2 exhaustive suite:**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_duckdb_store tests.test_logs tests.test_comms_loader -v`
   - Outcome: **`Ran 17 tests in 5.092s — OK`** (`17` passed, `0` failed, `0` errors, `0` skipped, `EXIT_CODE=0`).
3. **Full Developer B regression suite after Batch 2 fixes (`task-1019`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v`
   - Outcome: **`Ran 64 tests in 28.079s — OK`** (`64` passed, `0` failed, `0` errors, `0` skipped, `EXIT_CODE=0`).

---

## 3. Exhaustive Test Cases & Independent Expected Outcomes

| Test Method | Cases Covered | Independent Expected Outcome | Result |
| :--- | :--- | :--- | :--- |
| `test_serialization_and_utc_normalization` | `Decimal`, `NaN`/`Inf`, tz offset, `bytes`/base64, `_FakeNumpyScalar`, naive TZ, SQLite->DuckDB types | Exact serialized values, naive `ambiguous_no_tz` | **PASS** |
| `test_real_sqlite_snapshot_and_schema_metadata_read_only` | Live MWI `11` tables, `12` declared + empirical links, source hash immutability | Raw SHA-256 unchanged, PK/FK counts match raw `sqlite3` | **PASS** |
| `test_duckdb_import_repeatable_and_parity_live` + `test_stage2_full_cell_parity...` | Live double import, `3,299` rows / `22,927` cells parity, `4` rollback scenarios, unrelated table preservation | Raw SQLite `?mode=ro` cell-by-cell & table equality | **PASS** |
| `test_exhaustive_div2_edge_types_null_order_missing_table_and_repeat_drop` | Empty table, composite PK, keyless `NULL` rows, quoted identifiers/`BLOB`, 8-worker concurrency (`24` reads), source dropped-table cleanup, DuckDB missing-table parity | Full parity passes on `keyless_nulls`, dropped stale table removed while `unrelated_keep` preserved, missing table flagged `passed=False` | **PASS** |
| `test_real_dataset_logs_ingestion_and_locators` & `test_synthetic_multiline_csv...` & `test_pretty_json...` | `48,000` real log lines, multiline CSV (`line 2..4`), prose/KV/syslog/JSONL/JSON object | Exact physical lines and `data_row_index` | **PASS** |
| `test_exhaustive_div2_logs_bom_jsonl_encoding_isolation_and_edges` | `NotADirectoryError`/`FileNotFoundError`, empty/header-only CSV, BOM CSV header, BOM JSONL + mid-file `\xff\xfe` byte line isolation, unclosed CSV quotes, non-dict JSON array item | `timestamp_utc` key intact without `\ufeff`; JSONL line `2` isolated as `encoding_error` while lines `1, 3` remain `parsed` | **PASS** |
| `test_real_dataset_emails_and_slack_loading` & `test_synthetic_comms...` | `200` emails, `650` Slack msgs (`8` `null` `thread_ts`), duplicate IDs, EMP mismatch | Matches raw JSON counts verbatim | **PASS** |
| `test_exhaustive_div2_comms_bom_nul_traversal_and_malformed_inputs` | BOM in `emails.json` & `slack/*.json`, `..\\..`, `/etc/passwd`, `"bad\x00file.txt"`, malformed non-list/missing ID JSON | Unsafe attachments blocked (`<unsafe_path>:*`, `exists=False`), valid BOM JSON parses cleanly | **PASS** |

---

## 4. Defects Discovered & Fixes Applied (`Batch 2`)

1. **`DEF-DIV2-01` — False cell-parity failure on `NULL` rows & missing table `CatalogException` (`core/structured/duckdb_store.py`):**
   - *Reproduction:* `keyless_nulls` table with `(NULL, 1.5), ('Z', NULL)` failed `verify_full_cell_parity` because SQLite sorts `NULL`s first while DuckDB sorts `NULL`s last; additionally dropping a table in DuckDB raised `duckdb.CatalogException` instead of returning `passed=False`; re-importing after SQLite dropped a table left the stale table in DuckDB.
   - *Fix:* Added `NULLS LAST` to `ORDER BY` in `verify_full_cell_parity`, added `duck_tables` existence check reporting `"Missing table in DuckDB: {tname}"`, and cleaned stale tables previously recorded under the same `source_db_path` during re-import while preserving unrelated DuckDB tables.
2. **`DEF-DIV2-02` — UTF-8 BOM corrupted CSV/JSONL logs & invalid UTF-8 crashed JSONL streams (`core/structured/logs.py`):**
   - *Reproduction:* BOM-prefixed CSV created `'\ufefftimestamp_utc'`; invalid UTF-8 byte line inside `.jsonl` raised unhandled `UnicodeDecodeError` instead of per-line `encoding_error`.
   - *Fix:* Switched `_detect_json_log_mode`, JSON array/object loader, and CSV loader to `utf-8-sig`, and updated JSONL streaming to read bytes per line, strip UTF-8 BOM on line `1`, and yield `parse_status="encoding_error"` on invalid byte sequences.
3. **`DEF-DIV2-03` — UTF-8 BOM crashed `emails.json`/`slack/*.json` and NUL attachment names raised `ValueError` (`core/structured/comms_loader.py`):**
   - *Reproduction:* BOM `emails.json` raised `JSONDecodeError`; attachment `"bad\x00file.txt"` raised `ValueError: embedded null character` inside `Path.resolve()`.
   - *Fix:* Used `encoding="utf-8-sig"` in `load_emails` and `load_slack`, and guarded attachment resolution against `"\x00"` / `(OSError, ValueError)` so invalid/malicious paths return `AttachmentRef(..., relative_path="<unsafe_path>:...", exists=False)`.

---

## 5. Remaining Limitations & Git Status

- **Remaining Limitations:** Write-contention across concurrent writers on a single `.duckdb` file is untested by design (`DuckDBStore` uses short-lived connections and serves concurrent `read_only=True` readers). Windows symlinked attachment targets (`WinError 1314`) remain unexercised under restricted host privilege.
- **Database Immutability:** `mwi_enterprise.db` SHA-256 unchanged (`758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`).
- **Batch 2 Changed / Added Unstaged Files (18 prior staged files untouched):**
  - Modified: `core/structured/duckdb_store.py`, `core/structured/logs.py`, `core/structured/comms_loader.py`, `tests/test_duckdb_store.py`, `tests/test_logs.py`, `tests/test_comms_loader.py`
  - Added: `docs/division_2_exhaustive_test_report.md`
