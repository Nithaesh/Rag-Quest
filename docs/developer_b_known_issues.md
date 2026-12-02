# Developer B — Known Issues, Limitations & Open Decisions

**Last Verified Baseline:** Commit `bebbc61` + Exhaustive Batches 1–5 (`71/71` Developer B regression tests passing)

---

## Classification Key

- **Confirmed Defect:** Verified functional defect in Developer B code (all Batch 1–5 defects uncovered were resolved).
- **Known Limitation:** Intentional boundary, deterministic design trade-off, or deferred scope item.
- **Pending Cross-Team Decision:** Design/interface question requiring Developer A, B, and C agreement in Division 6.
- **Untested Behaviour:** Capability or edge condition not yet exercised by automated tests (**never** mislabeled as a confirmed failure).
- **External Dependency Limitation:** Environment or proxy issue outside Developer B code ownership.

---

## Master Issues & Limitations Register

| ID | Issue | Affected Module | Current Behaviour | Impact | Proposed Resolution | Owner | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`KI-01`** | Rule-based deterministic NL-to-SQL planner without active LLM | `core/structured/nl2sql.py` | `query_sql` invokes `_deterministic_sql_generator` (supports curated MWI domain queries & rejects unknown patterns with clarification/scope errors); `_attempt_deterministic_repair` repairs `SELECT *` only when `len(selected_cards) == 1`. | Unseen arbitrary natural-language phrasings cannot execute cleanly without a connected LLM `generator_fn`. | Keep deterministic path intact as safe fallback; wire `core/llm/` `get_llm()` into `generator_fn` during Division 6. | **Dev C + Dev B** | **Known Limitation** |
| **`KI-04`** | Windows symlink creation skipped under unprivileged client | `tests/test_profile.py`, `core/structured/profile.py` | `os.symlink` raises `[WinError 1314]` on unprivileged Windows shell; `discover_files` test checks `if sym_created` safely. | Symlink directory/file discovery inside `discover_files` has not been runtime-executed on this Windows host. | Verify symlink behavior on Linux CI or Developer Mode Windows host. | **Env / Dev B** | **Untested Behaviour** |
| **`KI-05`** | Unbounded total `EvidenceStore` record capacity & silent no-op on non-evidence tools | `core/evidence/store.py` | `MAX_CONTENT_CHARS=4000` and `list_records` `limit=[1,500]` bound outputs, while `EvidenceStore._records` has no global record cap; `add_from_tool_response` returns `{"inserted_ids": [], "duplicate_ids": []}` on `get_schema_cards` / `resolve_entity`. | Long investigations ingesting thousands of events rely on caller pagination (`limit=200`). | Monitor total store sizing in Division 6 orchestrator and document explicit tool-ingestion scope. | **Dev B + Dev C** | **Known Limitation** |
| **`KI-06`** | `[DOC: ...]` locator verification delegated | `core/evidence/verify.py` | `verify_source_locator` returns `verification_status="unsupported"` (`owner="developer-a"`) for `[DOC: ...]`. | Developer B cannot validate PDF/DOCX page claims independently. | Route `[DOC:]` locators to Developer A in Division 6 verification pipeline. | **Dev A + Dev C** | **Known Limitation** |
| **`KI-07`** | `ToolResponse` -> Pydantic `ToolResult` / `extra="forbid"` adapter missing | `core/structured/tools.py`, `core/evidence/store.py` | B returns `ToolResponse.to_dict()` dicts and accepts injected path/store kwargs; C schemas expect `ToolResult`/`Evidence` and `extra="forbid"` inputs. | Incompatible direct call boundary with Developer C LangGraph tools. | Build thin Division 6 dependency-injected Pydantic adapter layer (keep B core intact). | **Dev C + Dev B** | **Pending Cross-Team Decision** |
| **`KI-08`** | CSV physical line numbering (`INT-07`: header = line `1`, row `1` = line `2`) | `core/structured/logs.py`, `core/evidence/verify.py`, `docs/handoff.md` | Implemented cleanly across `logs.py`, `timeline.py`, `verify.py`, and tests; retains `data_row_index` alongside physical lines. | Potential `1`-line offset ambiguity if A/C number CSV from row 1 or 0-based index. | Confirm canonical convention across A, B, and C at Division 6 kickoff. | **A + B + C** | **Pending Cross-Team Decision** |
| **`KI-09`** | Shared `packages/contracts/*` & `docs/citation_policy.md` remain stubs | `packages/contracts/*`, `docs/citation_policy.md` | `1`-line / `3`-line placeholders kept preserved to avoid inventing unagreed A/B/C contracts. | Cross-team type imports are not centralized yet. | Populate shared Pydantic contracts in Division 6 once `.venv` and A/B/C schemas converge. | **A + B + C** | **Pending Cross-Team Decision** |
| **`KI-10`** | `.venv` missing `pytest`, `pydantic`, `langchain*`, `coverage`, `ruff` (`core/llm/` blocked) | `.venv/`, `tests/test_llm_infrastructure.py` | Corporate proxy `HTTP 407` blocked PyPI installs except `duckdb 2.0.1` & `sqlglot 30.36.0` (wheels); `unittest discover -s tests` exits `1` importing `test_llm_infrastructure.py`. | Developer C LLM infrastructure (`core/llm/*`) is unverified in this `.venv`; branch coverage was not instrumented. | Install `pyproject.toml[dev]` + `coverage` behind authenticated proxy or offline wheelhouse during Div 6 setup. | **Env / Dev C** | **External Dependency Limitation** |

---

## Resolved Known Issues (Batches 2–5)

- **`KI-02` (Resolved):** Exhaustive Validation Batches 2–5 completed across Divisions 2–5, expanding the Developer B regression suite from `61` to `71` passing tests with dedicated reports ([`division_2_exhaustive_test_report.md`](./division_2_exhaustive_test_report.md), [`division_3_exhaustive_test_report.md`](./division_3_exhaustive_test_report.md), [`division_4_exhaustive_test_report.md`](./division_4_exhaustive_test_report.md), [`division_5_exhaustive_test_report.md`](./division_5_exhaustive_test_report.md)), permanent `October 2026` aggregation verification, exact `MAX_*` SQL cap tests, `EvidenceStore` public helper tests, and timeline pagination tests beyond `200`.
- **`KI-03` (Resolved):** Added real live MWI heterogeneous contradiction verification (`[SQL: transactions:TXN-00013]` `FAILED_REVERSAL` vs `[LOG: payment_gateway.csv:46]` `SUCCESS`) plus `>500`-record `EvidenceStore` scan testing (`DEF-DIV5-01`).

---

## Verified Defects Fixed Across Batches 1–5

- **Batch 1 — Division 1 (`DEF-DIV1-01..05`):** Fixed in [`core/structured/profile.py`](../core/structured/profile.py) and [`scripts/profile_dataset.py`](../scripts/profile_dataset.py) ([`division_1_exhaustive_test_report.md`](./division_1_exhaustive_test_report.md)).
- **Batch 2 — Division 2 (`DEF-DIV2-01..03`):** `ORDER BY ... NULLS LAST` parity & missing/dropped SQLite table handling in [`core/structured/duckdb_store.py`](../core/structured/duckdb_store.py); `utf-8-sig` BOM handling & per-line JSONL encoding isolation in [`core/structured/logs.py`](../core/structured/logs.py); `utf-8-sig` BOM & `\x00`/`OSError` attachment traversal guard in [`core/structured/comms_loader.py`](../core/structured/comms_loader.py) ([`division_2_exhaustive_test_report.md`](./division_2_exhaustive_test_report.md)).
- **Batch 3 — Division 3 (`DEF-DIV3-01..02`):** Month/Q4 date windows incl. October 2026 in [`core/structured/nl2sql.py`](../core/structured/nl2sql.py); `GLOB`/`SIMILAR TO`/regex bound-filter validation in [`core/structured/validate.py`](../core/structured/validate.py) ([`division_3_exhaustive_test_report.md`](./division_3_exhaustive_test_report.md)).
- **Batch 4 — Division 4 (`DEF-DIV4-01..02`):** Full-candidate ambiguity check before `max_candidates=1` truncation in [`core/entities/resolve.py`](../core/entities/resolve.py); `entity_profiles` deduplication for multi-alias inputs in [`core/entities/timeline.py`](../core/entities/timeline.py) ([`division_4_exhaustive_test_report.md`](./division_4_exhaustive_test_report.md)).
- **Batch 5 — Division 5 (`DEF-DIV5-01`):** Paginated `EvidenceStore` scanning beyond `500` records inside `detect_contradiction_candidates` in [`core/evidence/contradictions.py`](../core/evidence/contradictions.py) ([`division_5_exhaustive_test_report.md`](./division_5_exhaustive_test_report.md)).
