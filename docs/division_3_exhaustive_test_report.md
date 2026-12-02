# Division 3 — Exhaustive Test Report (Batch 3)

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)
**Scope:** Schema Cards (`schema.py`), SQL Validator (`validate.py`), Deterministic NL-to-SQL & Repair (`nl2sql.py`), Safe Execution & Tools (`tools.py`)
**Baseline Commit:** `bebbc61` (`developer-b`, 18 previously staged files preserved intact)
**Batch Verdict:** **PASS WITH LIMITATIONS** *(rule-based NL2SQL active; external LLM `generator_fn` hook remains unverified offline)*

---

## 1. Test Objectives

Exhaustively validate Division 3 across:
- Exact AST & resource limit boundaries (`MAX_PARAMS=100` vs `101`, `MAX_JOINS=5` vs `6`, `MAX_CTES=3` vs `4`, `MAX_SUBQUERIES=3` vs `4`, `MAX_SQL_LENGTH=8000` vs `8001`, `ABSOLUTE_MAX_ROWS=500`, `INVALID_LIMIT` for `0` / `-1` / `1.5`).
- Parameter container & type validation (`str`/`dict` rejection, `Decimal("NaN")`, `float("inf")`, finite `Decimal`, quoted semicolons).
- Adversarial SQL & predicate bypass vectors (`GLOB`, `SIMILAR TO`, CTE `SELECT *`, `NUL` byte injection, `43` prior adversarial vectors).
- Deterministic NL-to-SQL repair loop (`_attempt_deterministic_repair`, `max_repairs` exhaustion, `EMPTY_QUESTION`).
- Independent live SQLite verification of the positive **October 2026** transaction aggregation (`1,269` records and `₹5,542,757.0` total) permanently committed into both `tests/test_sql_validation.py` and `tests/test_semantic_and_workflows.py` alongside the empty `Q3 2026` check (`0` rows, `total_amount_inr=None`).

---

## 2. Exact Commands & Results

1. **Pre-fix defect reproduction (`tests.test_sql_validation`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_sql_validation -v`
   - Outcome: Caught reproducible failures — `oct_res` returned `2500` rows instead of `1269` (missing month filter), and `SELECT emp_id FROM employees WHERE emp_id GLOB 'EMP*'` bypassed `require_bound_filters=True` without raising `UNBOUND_FILTER_LITERAL`.
2. **Post-fix Division 3 + Semantic suite (`tests.test_sql_validation`, `tests.test_semantic_and_workflows`, `task-1068`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_sql_validation tests.test_semantic_and_workflows -v`
   - Outcome: **`Ran 17 tests in 11.907s — OK`** (`17` passed, `0` failed, `0` errors, `0` skipped, `EXIT_CODE=0`).
3. **Full Developer B regression suite after Batch 3 fixes (`task-1073`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v`
   - Outcome: **`Ran 65 tests in 26.877s — OK`** (`65` passed, `0` failed, `0` errors, `0` skipped, `EXIT_CODE=0`).

---

## 3. Exhaustive Test Cases & Independent Expected Outcomes

| Test Method | Cases Covered | Independent Expected Outcome | Result |
| :--- | :--- | :--- | :--- |
| `test_adversarial_sql_rejected` | `43` injection/DDL/DML/PRAGMA/comment/file-read/oversized/star/param vectors | All `43/43` raise `SQLValidationError` | **PASS** |
| `test_exhaustive_div3_validator_exact_boundaries_params_and_adversarial` | `100`/`101` params, `5`/`6` joins, `3`/`4` CTEs, `3`/`4` scalar subqueries, `8000`/`8001` char SQL, `9999 -> 500` row clamp, `LIMIT 0/-1/1.5`, `NUL`, bad param types, `Decimal("NaN")`/`inf`, `GLOB`/`SIMILAR TO` unbound literals, CTE `SELECT *` | Exact pass/fail transitions on every boundary | **PASS** |
| `test_valid_parameterized_queries_and_limit_clamping` | Joins, aggregates, CTEs, quoted upper identifiers, `AND`/`OR`, `UNION ALL` | Normalized DuckDB SQL + accurate table tracking | **PASS** |
| `test_query_sql_nl2sql_repair_and_out_of_scope_clarification` | Top-N, group-by, out-of-schema clarification, `flaky_gen` repair, `always_star` cap exhaustion, `_attempt_deterministic_repair`, positive October 2026 aggregation | Direct `sqlite3 ?mode=ro` confirmed `1,269` rows and `5,542,757.0` total | **PASS** |
| `test_stage3_nl2sql_10_ground_truth_questions_against_raw_sqlite` | `10` domain NL questions + Q3 empty (`0` rows, `None` sum) + permanent positive October 2026 assertion | All compared against independent `sqlite3 ?mode=ro` queries | **PASS** |
| `test_real_duckdb_timeout_interruption_and_concurrent_isolation` | Multi-way `transactions` join interrupted at `0.05s` alongside `3` fast concurrent reads | `QUERY_TIMEOUT` in `< 3.0s`, `3/3` fast queries succeed | **PASS** |

---

## 4. Defects Discovered & Fixes Applied (`Batch 3`)

1. **`DEF-DIV3-01` — Deterministic NL-to-SQL ignored month-year / Q4 date windows (`core/structured/nl2sql.py`):**
   - *Reproduction:* Asking `"How many transactions happened in October 2026 and total amount?"` returned all `2,500` rows instead of `1,269` because `_deterministic_sql_generator` only checked `"q3"` and explicit `YYYY-MM-DD` pairs.
   - *Fix:* Added `_MONTH_WINDOWS_2026` supporting `Q3`, `Q4`, and `July`–`December` 2026 ISO UTC half-open bounds (`>= start`, `< end`), verified independently against raw SQLite (`1,269` rows, `5542757.0`).
2. **`DEF-DIV3-02` — `WHERE col GLOB 'lit'` bypassed `require_bound_filters=True` (`core/structured/validate.py`):**
   - *Reproduction:* `SELECT emp_id FROM employees WHERE emp_id GLOB 'EMP*'` passed `validate_sql(..., require_bound_filters=True)` because `sqlglot`'s `exp.Glob` wasn't listed in line 455's predicate tuple.
   - *Fix:* Defined `_COMPARISON_PREDICATES` adding `Glob`, `SimilarTo`, `RegexpLike`, `RegexpILike` (safely via `getattr`), blocking unbound filter literals across all pattern comparison operators.

---

## 5. Remaining Limitations & Git Status

- **Remaining Limitations:** Deterministic pattern NL-to-SQL (`_deterministic_sql_generator`) covers curated MWI entities/windows rather than open-ended semantic generation; live external LLM `generator_fn` execution remains blocked offline (`core/llm/` deps & API keys unavailable).
- **Database Immutability:** `mwi_enterprise.db` SHA-256 unchanged (`758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`).
- **Batch 3 Changed / Added Unstaged Files (cumulative with Batch 2, 18 prior staged files intact):**
  - Batch 3 Modified: `core/structured/nl2sql.py`, `core/structured/validate.py`, `tests/test_sql_validation.py`, `tests/test_semantic_and_workflows.py`
  - Batch 3 Added: `docs/division_3_exhaustive_test_report.md`
