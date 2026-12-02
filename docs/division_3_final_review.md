# Division 3 Final Review — Schema Cards, NL-to-SQL and Safe SQL Execution

---

## 1. Executive Verdict

**PASS WITH LIMITATIONS**

All Division 3 components — grounded schema cards ([`core/structured/schema.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/schema.py)), layered AST + allowlist + parameter-binding SQL validator ([`core/structured/validate.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/validate.py)), controlled NL-to-SQL planner with bounded repair ([`core/structured/nl2sql.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/nl2sql.py)), and structured tool interfaces (`get_schema_cards`, `query_sql`, `run_validated_sql`, `search_logs` in [`core/structured/tools.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/tools.py)) — are implemented, integrated with Divisions 1–2, and passing `32/32` unit, integration, and adversarial security tests. External LLM-backed NL-to-SQL generation (`generator_fn` hook) and Developer A/C end-to-end orchestration remain **UNVERIFIED** because `.env` has no LLM credentials and Developer A/C repositories are unavailable in this workspace.

---

## 2. Files Created or Modified

- **Created:**
  - [`core/structured/validate.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/validate.py) — Lexical + `sqlglot` AST + allowlist + parameter-binding + resource-limit SQL validator (`validate_sql`, `ValidatedSQL`, `SQLValidationError`).
  - [`core/structured/nl2sql.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/nl2sql.py) — Schema-card-driven NL-to-SQL planner, bounded repair loop, and clarification handling (`plan_and_validate_nl_sql`, `NL2SQLPlanResult`).
  - [`core/structured/tools.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/tools.py) — Standardized tool interfaces (`get_schema_cards`, `query_sql`, `run_validated_sql`, `search_logs`, `ToolResponse`) and aggregate provenance computation.
  - [`docs/division_3_final_review.md`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/docs/division_3_final_review.md) — This review report.
- **Modified:**
  - [`core/structured/schema.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/schema.py) — Added `SchemaCard`, `build_schema_cards_from_duckdb`, and `select_relevant_schema_cards` (stop-word-filtered scoring + 1-hop declared FK expansion).
  - [`core/structured/__init__.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/core/structured/__init__.py) — Exported Division 3 symbols.
  - [`pyproject.toml`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/pyproject.toml) — Added `"sqlglot>=30.36.0"`.
  - [`tests/test_sql_validation.py`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/tests/test_sql_validation.py) — Added 7 test methods (including 35 adversarial SQL sub-cases, live schema cards, aggregate provenance, NL-to-SQL + repair + out-of-scope clarification, timeout guard, and `search_logs`).
  - [`docs/handoff.md`](file:///C:/Users/GOBI%20KRISHNAN%20P/.gemini/antigravity/scratch/Developer%20B/docs/handoff.md) — Documented provisional Developer A/C interface contract and thin vertical-slice test plan.

---

## 3. Twelve-Point Division 3 Review Checklist

| # | Review Area | Observed Evidence | Status |
| :--- | :--- | :--- | :--- |
| 1 | Schema accuracy | `build_schema_cards_from_duckdb()` reads live DuckDB `DESCRIBE`, row counts, `_mwi_import_metadata`, and declared/empirical relationships (`11` cards matching `mwi_enterprise.db`) | Verified |
| 2 | SQL generation quality | `plan_and_validate_nl_sql()` selects bounded relevant cards (stop-word filtered), uses explicit columns (no `SELECT *`), binds `?` parameters, and returns `UNSUPPORTED_SCHEMA_QUESTION` / `OUT_OF_SQL_SCHEMA_SCOPE` when schema does not fit | Verified (deterministic planner; external LLM hook unconfigured) |
| 3 | SQL validation completeness | Lexical scanner + `sqlglot 30.36.0` AST (`from_` / `with_` / `Union` / subqueries) + global node walk + table/column/function allowlists | Verified |
| 4 | Security boundary | `35` adversarial SQL cases rejected (`multi_stmt`, `INSERT`/`UPDATE`/`DELETE`/`DROP`/`CREATE`/`ALTER`/`COPY`, `ATTACH`/`DETACH`/`INSTALL`/`LOAD`/`SET`/`PRAGMA`, prohibited CTEs, `_mwi_import_metadata`, `information_schema`, `src_sqlite.*`, `read_csv_auto`/`read_parquet`, `'file.csv'`, `current_setting`, `range(...)`, `CROSS JOIN`, `--`/`/*`, `'1'='1'`, inline literals, `SELECT *`, param mismatches, `NaN`) | Verified |
| 5 | Parameter binding | Positional `?` enforced for filter literals (`require_bound_filters=True`), parameter count and safe primitive types verified | Verified |
| 6 | Execution & limits | Read-only DuckDB connection (`read_only=True`), outer `LIMIT` clamped (`<= 500`), `MAX_JOINS=5`, `MAX_CTES=3`, `MAX_SUBQUERIES=3`, and `threading.Timer` + `conn.interrupt()` timeout tested (`QUERY_TIMEOUT`) | Verified |
| 7 | Serialization | All results pass through `serialize_record()` (`Decimal`, `datetime`, `NaN`/`Inf`, `bytes`, NumPy scalars) | Verified |
| 8 | Provenance | Detail queries emit `[SQL: <table>:<pk>]`; aggregate queries emit `source_references=[]` and populate `provenance["aggregate_provenance"]` with `exact_sql`, `bound_parameters`, `source_tables`, `db_sha256`, `contributing_record_count`, paginated `contributing_primary_keys`, and explicit non-row citation note | Verified |
| 9 | Error handling | Sanitized structured `ToolResponse` errors (`error.code`, `error.message`) without raw stack traces | Verified |
| 10 | Regression & adversarial tests | All 32 tests across Divisions 1, 2, and 3 pass (`32 passed, 0 failed, 0 skipped`) | Verified |
| 11 | Documentation | `docs/division_3_final_review.md` and `docs/handoff.md` updated | Verified |
| 12 | Compatibility with Div 1 & 2 | Uses `DuckDBStore`, `iter_log_records`, `parse_utc_timestamp`, `serialize_record`, and `inspect_sqlite_schema_metadata` directly without duplication | Verified |

---

## 4. Known Limitations

1. **Developer A & C Implementations Unavailable:** Tool registry compatibility and cross-source citation models remain **UNVERIFIED** (`ToolResponse` is a provisional Developer B contract).
2. **External LLM Adapter Unconfigured:** `nl2sql.py` uses a deterministic schema-grounded planner by default and exposes `generator_fn` for future LLM integration (LLM API keys/endpoints are not configured in `.env`).
3. **DuckDB `conn.interrupt()`:** Timeout protection uses `threading.Timer` calling `conn.interrupt()` (tested via mocked slow execution; real DuckDB cancellation timing depends on DuckDB C++ interrupt checkpoints).
4. **`pytest` Not Installed:** Tests run cleanly via stdlib `unittest` due to PyPI proxy `407` on `pip` CLI.
