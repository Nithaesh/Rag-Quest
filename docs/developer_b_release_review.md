# Developer B — Complete System Stabilisation & Pre-Integration Release Review

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)  
**Owner:** Developer B  
**Scope Released:** Divisions 1, 2, 3, 4, and 5 (`core/structured/`, `core/entities/`, `core/evidence/`, `scripts/profile_dataset.py`, `tests/`, `docs/`)  
**Target Branch / Remote:** `developer-b` -> `origin/developer-b` (`https://github.com/Nithaesh/Rag-Quest.git`)  

---

## 1. Executive Verdict

**RELEASE READY WITH LIMITATIONS**

All five Developer B divisions are technically validated, semantically tested against independent raw SQLite/source ground truths, hardened against injection/traversal/precision defects discovered during testing, and passing **`55/55` Developer B unit, integration, semantic, and cross-module workflow tests** (`0` failures, `0` skipped). External dependencies (`pytest`, `pydantic`, `langchain*` blocked by proxy HTTP 407) causing collection error on Developer C's untouched `tests/test_llm_infrastructure.py`, unconfigured external LLM credentials in `.env`, provisional CSV line-offset sign-off (`INT-07`), and deferred Division 6 Pydantic adapters (`ToolResponse` -> `ToolResult`) remain explicit documented limitations.

---

## 2. Division 1 Review — Dataset Profiling & Baseline

- **Modules:** [`core/structured/profile.py`](../core/structured/profile.py), [`scripts/profile_dataset.py`](../scripts/profile_dataset.py), [`docs/data_dictionary.md`](./data_dictionary.md), [`tests/test_profile.py`](../tests/test_profile.py).
- **Verified Capabilities:** Strict read-only SQLite URI profiling (`?mode=ro`), `PRAGMA integrity_check` + `foreign_key_check`, conservative format detection (identifying `.json` JSONL files vs JSON arrays), fault isolation per unreadable/malformed file, and zero PII leakage into profile summaries.
- **Recomputed Baseline Parity:** Exact match against independent raw counts: `44` files, `10,896,280` bytes, `11` SQLite tables, `3,299` rows, `0` FK violations, `0` NULL PKs.

---

## 3. Division 2 Review — Structured Storage & Ingestion

- **Modules:** [`core/structured/duckdb_store.py`](../core/structured/duckdb_store.py), [`core/structured/schema.py`](../core/structured/schema.py), [`core/structured/logs.py`](../core/structured/logs.py), [`core/structured/comms_loader.py`](../core/structured/comms_loader.py), and associated test modules.
- **Verified Capabilities:** Live `duckdb 2.0.1` atomic import preserving PK/`NOT NULL`/types, full `3,299`-row cell-by-cell parity (`verify_full_cell_parity`), rollback verified across fresh destination, populated destination, repeated import, and injected mid-transaction metadata failure; multi-thread `read_only=True` concurrency; physical line preservation across all `6` logs (`48,000` records including multiline CSV spans); `200` emails + traversal-safe attachments; `650` Slack messages retaining `8` `null` `thread_ts` root messages; `Decimal`/`NaN`/`Inf`/`bytes`/UTC serialization.

---

## 4. Division 3 Review — Schema Cards, NL-to-SQL & Safe Execution

- **Modules:** [`core/structured/schema.py`](../core/structured/schema.py), [`core/structured/validate.py`](../core/structured/validate.py), [`core/structured/nl2sql.py`](../core/structured/nl2sql.py), [`core/structured/tools.py`](../core/structured/tools.py), [`tests/test_sql_validation.py`](../tests/test_sql_validation.py).
- **Verified Capabilities:** Grounded `11` schema cards, lexical + `sqlglot 30.36.0` AST + lowercase table/column/function allowlists + `?` parameter binding + row/join/CTE/param limits (`MAX_PARAMS=100`, `ABSOLUTE_MAX_ROWS=500`), real DuckDB `conn.interrupt()` cancellation at `0.05s` without interrupting concurrent fast queries, compound `AND`/`OR`/`UNION ALL` predicates (`DEF-STAB-02` fix), and aggregate provenance retaining `exact_sql`, bound params, snapshot hash, and paginated contributing keys.
- **Clarification:** Currently runs `_deterministic_sql_generator` (updated with `FROZEN`, `FAILED_REVERSAL`, `REFUNDED`, `APPEALED`, `DELAYED`, unapproved/severity filters, and ambiguous-question clarification). No live production LLM is configured or wired in `.env`; the `generator_fn` hook remains ready for Division 6.

---

## 5. Division 4 Review — Deterministic Entity Resolution & Timelines

- **Modules:** [`core/entities/resolve.py`](../core/entities/resolve.py), [`core/entities/timeline.py`](../core/entities/timeline.py), [`core/entities/__init__.py`](../core/entities/__init__.py), [`core/structured/tools.py`](../core/structured/tools.py) (`resolve_entity`, `build_timeline`).
- **Verified Capabilities:** 3-tier deterministic matching (`9,279` canonical IDs indexed on live MWI data; `72` unique emails; `120` unique handles; `132` normalized names; `5,818` IPs), strict record-vs-person separation (`PAY-8001` separates `CR-601` creator from `EMP-040` approver; `TXN-00001` stays `transaction_record`), non-auto-merging ambiguity/conflict/candidate classifications, and cross-source UTC chronological ordering across `9` SQLite tables, all `6` logs, emails, and Slack (retaining `missing`, `ambiguous_no_tz`, `invalid`, and `ambiguous_conflicting_timestamps` events separately, and preserving all `8` Slack messages lacking `thread_ts`).

---

## 6. Division 5 Review — Evidence Store, Locator Verification, Provenance & Contradictions

- **Modules:** [`core/evidence/store.py`](../core/evidence/store.py), [`core/evidence/verify.py`](../core/evidence/verify.py), [`core/evidence/provenance.py`](../core/evidence/provenance.py), [`core/evidence/contradictions.py`](../core/evidence/contradictions.py), [`core/evidence/__init__.py`](../core/evidence/__init__.py).
- **Verified Capabilities:** Non-colliding `EV-SRC-*` / `EV-QRY-*` / `EV-AGG-*` namespaces, bounded `MAX_CONTENT_CHARS = 4000`, idempotent deduplication, read-only verification for `[SQL: table:pk]` (single & `|` composite PKs, keyless unsupported), `[LOG: file:line]` (path traversal guard, CSV line 1 header rejection, multiline CSV spans), `[EMAIL: id]`, and `[SLACK: id]`, explicit `unsupported` delegation for `[DOC: ...]`, `Decimal`-exact arithmetic (`decimal_sum`, `decimal_avg`) and secret parameter scrubbing, and evidence-pool-isolated non-adjudicated contradiction detection with currency/unit compatibility (`UnassessedComparison`).

---

## 7. Technical Test Results (Stage 9 Gate)

- **Complete Developer B Regression Suite (12 Modules):**
  - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v`
  - Result: **`Ran 55 tests in 145.440s` — `OK`** (`DEV_B_ALL_EXIT=0`; `55` passed, `0` failed, `0` errors, `0` skipped).
- **Full Repository Discovery (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):**
  - Result: `Ran 56 tests in 128.766s` — **`FAILED (errors=1)`** (`DISCOVER_EXIT=1`): `55` Developer B tests passed; `1` import error in Developer C's untouched `tests/test_llm_infrastructure.py` (`ModuleNotFoundError: No module named 'pytest'`).

---

## 8. Semantic Test Results & 9. Ground-Truth Methodology

Independent expected answers were queried directly from read-only `mwi_enterprise.db` (`?mode=ro`) and controlled synthetic fixtures inside [`tests/test_semantic_and_workflows.py`](../tests/test_semantic_and_workflows.py):

| # | NL Question | Expected SQL Meaning / Ground Truth | Outcome |
| :-: | :--- | :--- | :--- |
| 1 | `Show payout PAY-8001` | Exact row lookup (`CR-601`, `EMP-040`) | Verified (`0` drift) |
| 2 | `List FROZEN payouts` | Filtered row count (`33` rows) | Verified |
| 3 | `How many FROZEN payouts and total net_inr?` | `COUNT=33` & `SUM(net_inr)` matching raw SQLite | Verified |
| 4 | `Count, sum and average net_inr for PAID payouts` | `COUNT=233`, exact `SUM`/`AVG`, paginated contributing keys | Verified |
| 5 | `How many SEV-1 incidents exist?` | Exact `SEV-1` incident count | Verified |
| 6 | `How many transactions happened in Q3 2026 and total amount?` | Empty window in `mwi_enterprise.db` (`COUNT=0`; transactions start `2026-10-01T01:08:50Z`); non-empty `October 2026` check (`1,269` rows, `₹5,542,757.0`) was run externally via one-off query rather than committed in `tests/` | `DEF-STAB-02` AST compound filter verified; committed test asserts `record_count == 0` only |
| 7 | `How many PAID payouts for Partner creators?` | Joined `payouts JOIN creators` multi-filter `PAID` + `Partner` | Verified |
| 8 | `How many unapproved payouts are there?` | Missing-value filter `approved_by IS NULL` (`67` rows) | Verified |
| 9 | `How many pending status records exist?` | Ambiguous across tables -> `clarification_needed=True` | Verified |
| 10 | `What did Slack say about RTMP syslog errors?` | Out of SQL scope -> `clarification_needed=True` | Verified |

---

## 10. False-Positive & False-Negative Results

- **Entity Resolution Ground-Truth Benchmark (8-Case Controlled Set):**
  - `TP = 4`, **`FP = 0`**, `FN = 0`, `preserved_non_merges = 4` (cross-entity name collision `"Alex Morgan"`, duplicate email `"dup@mwi.in"`, unknown ID `"UNKNOWN-999"`, weak IP `"10.1.1.1"`).
- **Contradiction Candidate Benchmark (4-Scenario Controlled Pool):**
  - `TP = 2` (`txn_id:TXN-1` status + timestamp conflict), **`FP = 0`**, `FN = 0` — **Precision = `1.0`**, **Recall = `1.0`**; `unassessed_comparisons = 2` (`INR` vs `USD` currency mismatch; `seconds` vs `milliseconds` unit mismatch); transient log sequences (`SUCCESS` then `FAILED` on `EMP-9`) cleanly ignored (`0` false positives).

---

## 11. Cross-Module Workflow Results (Stage 6 Workflows A–D)

All four full-pipeline workflows passed live against the MWI dataset in [`TestStage6CrossModuleWorkflowsAD`](../tests/test_semantic_and_workflows.py):
- **Workflow A:** `get_schema_cards` -> `query_sql` -> bounded provenance -> `EvidenceStore.add_from_tool_response` -> `verify_source_locator` (`PAY-8001` Decimal match).
- **Workflow B:** `search_logs` (`auth_access.log`, `EMP-020`) -> `resolve_entity` -> `build_timeline` -> physical line verification & `EvidenceStore` ingestion.
- **Workflow C:** `[SLACK: SL-0051]` (`thread_ts=None`) + `[EMAIL: EM-0018]` -> verified `user_id -> emp_id` resolution -> timeline retention -> locator verification -> `EvidenceStore`.
- **Workflow D:** Combined `EMP-001` + `CR-601` timeline + aggregate `PAID` payout query -> `EV-AGG-*` (`original_locator=None`) separated from `EV-SRC-*` -> `detect_contradiction_candidates` cleanly returns `0` false contradictions.

---

## 12. Security Assessment

- AST + lexical + schema-allowlist + `?` parameter binding + limit enforcement blocks `43/43` adversarial SQL vectors while passing legitimate `AND`/`OR`/`UNION ALL`/quoted-identifier SQL.
- Real DuckDB `conn.interrupt()` cancels runaway joins in `< 3.0s` without disrupting concurrent fast reads; post-timeout store remains healthy.
- Log/attachment paths enforce strict `is_relative_to` + filename traversal checks (`PATH_TRAVERSAL_BLOCKED`), metadata/connection errors sanitize exceptions, and raw dataset/profile/`.env`/`.venv` remain `.gitignore`-excluded.

---

## 13. Data Integrity & 14. Performance

- **Data Integrity:** `mwi_enterprise.db` SHA-256 unchanged at `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`; **`22,927 / 22,927` cells** across `3,299` rows and `11` tables passed DuckDB parity; rollback verified across all `4` failure modes.
- **Single-Shot Exploratory Stage 8 Live Timings (Real MWI Dataset — unrepeated runs with shared OS disk cache, not repeated statistical benchmarks):**
  - Dataset profiling (`44` files): `0.591s`
  - SQLite-to-DuckDB full import (`11` tables, `3,299` rows): `0.697s`
  - Full log ingestion (`6` files, `48,000` records): `0.925s`
  - Email + Slack directory load (`200` + `650` msgs): `0.047s`
  - Validated aggregate SQL (`COUNT` + `SUM` + keys): `4.078s`
  - Cross-source entity index build (`9,279` IDs, `48k` logs): `11.747s` (`1.355s`–`1.846s` warm disk cache)
  - Warm entity resolution (`EMP-020`): `0.00033s`
  - Warm timeline build (`EMP-001` + `CR-601`, `200` cap): `0.7969s`
  - Evidence store ingestion (`200` timeline events): `0.0865s`
  - Live SQL + CSV locator verification (`2` checks): `1.9724s`
  - Contradiction candidate scan (`200` pool records): `0.0400s`

---

## 15. Reproducibility & 16. Dependency Limitations

- **Verified Installed Packages (`.venv`, Python `3.12.0`):** `duckdb==2.0.1`, `sqlglot==30.36.0`, `pip==23.2.1`.
- **Reproducibility Caveat:** Fresh `pip install` from PyPI was NOT executable in this environment due to corporate/local proxy `HTTP 407`, so `pytest`, `pydantic`, `langchain*`, `numpy`, `ruff` listed in `pyproject.toml` remain unverified in `.venv`. All Developer B runtime behavior relies solely on Python 3.12 stdlib + `duckdb 2.0.1` + `sqlglot 30.36.0`.

---

## 17. Remaining & Remediated Defects

### Remediated During Stabilisation
1. **`DEF-STAB-01` (Low — Unused Imports):** Removed unused `EmailRecord`, `SlackMessage`, `field`, `_norm_str` imports from `core/entities/timeline.py`.
2. **`DEF-STAB-02` (High — SQL Compound Filter Rejection):** `sqlglot 30.36.0` subclasses `exp.And` / `exp.Or` from `exp.Func`; excluded `(exp.And, exp.Or)` from `_ALLOWED_FUNC_NAMES` rejection in `core/structured/validate.py`.
3. **`DEF-STAB-03` (Medium — Incomplete NL2SQL Filter Coverage):** Added real dataset statuses (`FROZEN`, `FAILED_REVERSAL`, `REFUNDED`, `APPEALED`, `DELAYED`), unapproved/severity filters, ID-only table hints, and `AMBIGUOUS_SCHEMA_QUESTION` clarification in `core/structured/nl2sql.py`.
4. **`DEF-STAB-04` (Medium — Spurious ID Unassessed Currency Comparison):** Restricted `_infer_currency` / `_infer_unit` in `core/evidence/contradictions.py` away from ID columns (`payout_id`, etc.).

### Deferred Open Items (Non-Blocking for B Release; Division 6 / Environment Scope)
- **`AUD-06` / `AUD-08`:** Developer C `ToolResult` / `Evidence` / `extra="forbid"` thin Pydantic adapters & unified `source_type` taxonomy.
- **`AUD-07`:** `.venv` missing `pytest` / `langchain_core` (`test_llm_infrastructure.py`).
- **`AUD-09` (`INT-07`):** Provisional CSV header line `1` / data line `2` agreement with A/C.
- **`AUD-10` / `AUD-11`:** External LLM `generator_fn` wiring and shared `packages/contracts/*` / placeholder cleanup at A+B+C integration.

---

## 18. Exact Git Release Changes & 19. Release Recommendation

- **Files Included in Developer B Release Commit (`developer-b`):**
  - Modified: `core/entities/__init__.py`, `core/evidence/__init__.py`, `core/structured/__init__.py`, `core/structured/nl2sql.py`, `core/structured/tools.py`, `core/structured/validate.py`, `docs/handoff.md`, `tests/test_duckdb_store.py`, `tests/test_entities.py`, `tests/test_sql_validation.py`, `tests/test_timeline.py`.
  - Added: `core/entities/resolve.py`, `core/entities/timeline.py`, `core/evidence/contradictions.py`, `core/evidence/provenance.py`, `core/evidence/store.py`, `core/evidence/verify.py`, `docs/comprehensive_project_review.md`, `docs/developer_b_release_review.md`, `docs/developer_b_stabilisation_baseline.md`, `docs/division_4_final_audit.md`, `docs/division_4_review.md`, `docs/division_5_review.md`, `tests/test_contradictions.py`, `tests/test_evidence_store.py`, `tests/test_evidence_verify.py`, `tests/test_provenance.py`, `tests/test_semantic_and_workflows.py`.
- **Excluded Safely (`.gitignore`):** `.venv/`, `.env`, `data/raw/*`, `data/profile/*`, `data/store/*`.
- **Recommendation:** **RELEASE READY WITH LIMITATIONS** — safe to commit and push to `origin/developer-b`, then proceed to **Division 6 (A/B/C Integration)** upon user authorization.
