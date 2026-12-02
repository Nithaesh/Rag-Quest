# Developer B — Testing & Validation Guide

**Target Runtime:** Windows PowerShell / Linux/macOS with Python `3.11+` (`Python 3.12.0` verified)
**Test Framework:** Standard library `unittest` (requires only `.venv` packages `duckdb>=2.0.1` and `sqlglot>=30.36.0`; does not require `pytest` or network access)

---

## 1. Environment & Dataset Setup

1. Activate or invoke `.venv` Python directly (if `Activate.ps1` is blocked by execution policy, invoke `.\.venv\Scripts\python.exe`):
   ```powershell
   .\.venv\Scripts\python.exe -c "import sys, duckdb, sqlglot; print(sys.version, duckdb.__version__, sqlglot.__version__)"
   ```
   Expected minimum versions: Python `3.12.0`, `duckdb 2.0.1`, `sqlglot 30.36.0`.
2. Ensure the read-only dataset resides at `data/raw/mwi_dataset/` (gitignored):
   - `database/mwi_enterprise.db` (`409,600` bytes, `11` tables, `3,299` rows, **`22,927` cells**, SHA-256 `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`)
   - `logs/` (`6` files, `48,000` records)
   - `emails/` (`200` emails + `2` attachments)
   - `slack/` (`7` channels, `60` users, `650` messages)
   - `documents/` (`30` files: `20` PDF, `5` DOCX, `3` MD, `2` TXT)

> [!IMPORTANT]
> Never write to `data/raw/mwi_dataset/`. All SQLite connections must use `?mode=ro`, and tests operating on modified files must use temporary copies inside `tempfile.TemporaryDirectory()`.

---

## 2. Full Developer B Regression Suite

Run all 12 active Developer B modules explicitly (excludes Developer C's untouched `tests/test_llm_infrastructure.py`, which requires `pytest` / `langchain_core`):

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v
```
- **Observed Result (Post-Batches 1–5):** `Ran 71 tests in 41.643s — OK` (`EXIT_CODE=0`, `0` skipped, `0` failed).
- **Full Repo Auto-Discovery (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):** Runs all `71` Developer B tests cleanly and fails collection on `tests/test_llm_infrastructure.py` (`ModuleNotFoundError: No module named 'pytest'`, exit `1`) unless `pytest` + LLM deps are installed.

---

## 3. Module-by-Module Test Commands & Synthetic vs. Live Coverage

| Scope | Command | Real Data vs. Synthetic | What It Validates |
| :--- | :--- | :--- | :--- |
| **Div 1: Profiler & CLI** | `.\.venv\Scripts\python.exe -m unittest tests.test_profile -v` | Both (`17` synth/edge + `1` full live MWI check) | Discovery, BOM/CSV/JSON/DOCX/PDF format detection, SQLite FK/PK/nulls, relationship heuristics, timezone offsets/naive ambiguity, fault isolation, CLI (`18` tests) |
| **Div 2: DuckDB Storage** | `.\.venv\Scripts\python.exe -m unittest tests.test_duckdb_store -v` | Both | `Decimal`/`NaN`/`Inf`/`bytes`/UTC serialization, live import, atomic rollback on failure, unrelated table survival, `NULLS LAST` parity, dropped table cleanup, concurrent `read_only=True` readers (`10` tests) |
| **Div 2: Log Ingestion** | `.\.venv\Scripts\python.exe -m unittest tests.test_logs -v` | Both | Physical line accuracy across `6` MWI logs (`48,000` records), UTF-8 BOM JSON/CSV handling, JSONL encoding isolation, multiline quoted CSV & malformed-line isolation (`4` tests) |
| **Div 2: Email & Slack** | `.\.venv\Scripts\python.exe -m unittest tests.test_comms_loader -v` | Both | `200` emails + BOM + attachments + `\x00`/traversal block; `650` Slack msgs preserving `8` `null` `thread_ts` (`3` tests) |
| **Div 3: SQL Security, NL2SQL & Tools** | `.\.venv\Scripts\python.exe -m unittest tests.test_sql_validation -v` | Both | Adversarial SQL attack payloads (`43+` subTests), exact `MAX_*` caps (`100`/`101`, `5`/`6`, `3`/`4`, `8000`/`8001`), `GLOB`/`SIMILAR TO` bound checks, October 2026 (`1,269` rows / `5542757.0`), schema cards, repair, real DuckDB `conn.interrupt()` timeout, `search_logs` (`8` tests) |
| **Div 4: Entity Resolution** | `.\.venv\Scripts\python.exe -m unittest tests.test_entities -v` | Both | Live canonical index (`9,279` IDs), record-vs-person separation, duplicate email/handle/name conflict fixture, false-merge & `max_candidates=1` ambiguity preservation (`4` tests) |
| **Div 4: Cross-Source Timelines** | `.\.venv\Scripts\python.exe -m unittest tests.test_timeline -v` | Both | Deterministic tie-breaking, TZ bounds, ambiguous/invalid segregation, multi-alias dedup, pagination past `200` (`>500` events), live Slack `SL-0051` + multi-source timeline (`3` tests) |
| **Div 5: Evidence Store** | `.\.venv\Scripts\python.exe -m unittest tests.test_evidence_store -v` | Both | `EV-SRC`/`EV-QRY`/`EV-AGG` namespace non-collision, `4000`-char bounding, dedup, `list_records`, `export_snapshot_json`, `add_from_timeline_event`, collision guards, Div 3/4 tool ingestion (`3` tests) |
| **Div 5: Locator Verification** | `.\.venv\Scripts\python.exe -m unittest tests.test_evidence_verify -v` | Both | `[SQL:]` single/composite PK lookup, `[LOG:]` CRLF/OOB/traversal guard & CSV line `1` rejection, `[EMAIL:]`, `[SLACK:]`, `[DOC:] -> unsupported`, structured claim status matrix (`2` tests) |
| **Div 5: Provenance** | `.\.venv\Scripts\python.exe -m unittest tests.test_provenance -v` | Both | Parameter redaction, `Decimal` sum/avg + non-finite error rejection, key pagination past end, DuckDB + SQLite CTE/aggregate parity (`3` tests) |
| **Div 5: Contradictions** | `.\.venv\Scripts\python.exe -m unittest tests.test_contradictions -v` | Both | Subject isolation, incompatible currency/unit (`UnassessedComparison`), transient log filtering, `>500` store pagination, live MWI `TXN-00013` SQL-vs-log contradiction (`4` tests) |
| **Semantic Ground Truth & Workflows A–D** | `.\.venv\Scripts\python.exe -m unittest tests.test_semantic_and_workflows -v` | Both | Full **`22,927`-cell** parity across `3,299` rows, `4` rollback modes, `11` NL2SQL checks (incl. Q3 empty & October 2026 positive `1,269` rows / `₹5,542,757.0`), `8`-case entity & `4`-case contradiction benchmarks, end-to-end Workflows A–D (`9` tests) |

---

## 4. Direct Dataset & Parity Sanity Checks

- **Profile CLI (writes gitignored artifacts to `data/profile/`):**
  ```powershell
  .\.venv\Scripts\python.exe scripts\profile_dataset.py
  ```
- **SQLite Source Immutability Hash Check:**
  ```powershell
  .\.venv\Scripts\python.exe -c "import hashlib; print(hashlib.sha256(open('data/raw/mwi_dataset/database/mwi_enterprise.db','rb').read()).hexdigest())"
  ```
  Must equal `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`.

---

## 5. Exhaustive Testing Programme Status

- **Batch 1 (Division 1):** Completed (`18/18` passed, `5` defects fixed) — see [`docs/division_1_exhaustive_test_report.md`](./division_1_exhaustive_test_report.md).
- **Batch 2 (Division 2):** Completed (`17/17` Div 2 tests, `64/64` regression, `3` defects fixed) — see [`docs/division_2_exhaustive_test_report.md`](./division_2_exhaustive_test_report.md).
- **Batch 3 (Division 3):** Completed (`17/17` Div 3 + semantic tests incl. October 2026, `65/65` regression, `2` defects fixed) — see [`docs/division_3_exhaustive_test_report.md`](./division_3_exhaustive_test_report.md).
- **Batch 4 (Division 4):** Completed (`7/7` Div 4 tests, `67/67` regression, `2` defects fixed) — see [`docs/division_4_exhaustive_test_report.md`](./division_4_exhaustive_test_report.md).
- **Batch 5 (Division 5):** Completed (`12/12` Div 5 tests, **`71/71`** final regression, `1` defect fixed) — see [`docs/division_5_exhaustive_test_report.md`](./division_5_exhaustive_test_report.md).
