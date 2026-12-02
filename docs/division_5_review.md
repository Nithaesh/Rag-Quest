# Division 5 Final Review — Evidence Store, Locator Verification, Provenance & Contradiction Candidates

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)  
**Branch / HEAD:** `developer-b` at `bcee2ad` (audit patch & Division 4 changes preserved intact)  
**Verdict:** **PASS WITH LIMITATIONS**  

---

## 1. Architecture & Implemented Modules

Division 5 completes Developer B's evidence, locator verification, provenance, and evidence-scoped contradiction candidate infrastructure inside `core/evidence/`:

| File | Responsibility | Key Exports |
| :--- | :--- | :--- |
| [`core/evidence/store.py`](../core/evidence/store.py) | Investigation-scoped bounded `EvidenceStore` distinguishing original records (`EV-SRC-*`) from derived queries (`EV-QRY-*`) and aggregates (`EV-AGG-*`) | `EvidenceStore`, `EvidenceRecord`, `make_source_evidence`, `make_derived_evidence`, `compute_source_evidence_id`, `compute_derived_evidence_id`, `MAX_CONTENT_CHARS` |
| [`core/evidence/verify.py`](../core/evidence/verify.py) | Deterministic locator verification against DuckDB/SQLite, physical log lines, emails, and Slack messages | `verify_source_locator`, `verify_structured_claims`, `LocatorVerificationResult`, `VALID_VERIFICATION_STATUSES` |
| [`core/evidence/provenance.py`](../core/evidence/provenance.py) | Query/aggregate provenance models, parameter secret scrubbing, snapshot status, and `Decimal`-exact aggregation helpers | `DerivationProvenance`, `build_derivation_provenance`, `decimal_sum`, `decimal_avg`, `sanitize_parameters`, `sanitize_snapshot_info` |
| [`core/evidence/contradictions.py`](../core/evidence/contradictions.py) | Evidence-pool-isolated contradiction candidate & currency/unit incompatibility detection | `detect_contradiction_candidates`, `ContradictionScanResult`, `ContradictionCandidate`, `UnassessedComparison` |
| [`core/evidence/__init__.py`](../core/evidence/__init__.py) | Clean public package export surface | Re-exports all Division 5 classes and functions |
| [`tests/test_evidence_store.py`](../tests/test_evidence_store.py) | Unit + live Div 3/4 ingestion, deduplication, bounding, and serialization tests | `2` test methods |
| [`tests/test_evidence_verify.py`](../tests/test_evidence_verify.py) | SQL/log/email/Slack locator checks, path traversal block, CSV header line 1, multiline CSV, DOC boundary | `2` test methods |
| [`tests/test_provenance.py`](../tests/test_provenance.py) | SELECT/CTE/`COUNT`/`SUM`/`AVG` provenance, pagination, `Decimal`, UTC/ambiguous timestamps, Div 3 parity | `2` test methods |
| [`tests/test_contradictions.py`](../tests/test_contradictions.py) | Subject/pool isolation, currency/unit mismatch `UnassessedComparison`, conflict detection, non-adjudication | `2` test methods |

---

## 2. Evidence Contract & Provenance Policy

1. **Source vs. Derived Non-Collision:**
   - Original source records use `evidence_id = EV-SRC-<sha256(source_record|source_type|original_locator)[:16]>`. Same `(source_type, original_locator)` yields identical IDs; different `source_type` values never collide; missing/empty `original_locator` raises `ValueError`.
   - Query-derived results (`EV-QRY-*`) and aggregate summaries (`EV-AGG-*`) use separate SHA-256 namespaces over canonical SQL, serialized parameters, and snapshot SHA-256. Aggregate evidence always retains `original_locator=None`.
2. **Bounded Content & Safe Serialization:** `content` is bounded at `MAX_CONTENT_CHARS = 4000` with explicit `content_truncated=True`. `structured_fields`, `provenance`, and `metadata` pass through `serialize_record` (preserving `Decimal` strings, UTC ISO dates, `NaN/Inf -> None`, Base64 bytes).
3. **Provenance & Aggregate Handling (`provenance.py`):**
   - Captures `exact_sql`, `bound_parameters` (with secret/password/token keys scrubbed as `<REDACTED>`), `source_tables`, `snapshot` (`verified_snapshot` vs `snapshot_missing`), `executed_at_utc` + `executed_timestamp_status` (preserving `ambiguous_no_tz`), paginated `contributing_primary_keys` (`keys_limit`, `keys_offset`, `contributing_keys_truncated`), and explicit non-citation note.
   - `decimal_sum` / `decimal_avg` enforce finite `Decimal` arithmetic (`"20.00"` exact scale) without float drift.

---

## 3. Locator Verification Rules (`verify.py`)

Returned `verification_status` values: `"verified"`, `"not_found"`, `"malformed"`, `"unsupported"`, `"ambiguous"`, `"source_unavailable"`, `"verification_error"`.

- **`[SQL: <table>:<pk>]`:** Validates table name against `store.list_tables()` allowlist (excluding internal `_mwi_import_metadata`), verifies primary key definition (`unsupported` for keyless tables or malformed composite keys; supports `|`-delimited composite PKs), binds values with `?` read-only, and distinguishes `0` rows (`not_found`), `1` row (`verified`), and `>1` rows (`ambiguous`).
- **`[LOG: <filename>:<line>]`:** Enforces strict single-filename validation (`..`, `/`, `\`, `:`, NUL blocked with `PATH_TRAVERSAL_BLOCKED`), verifies CSV line `1` is rejected (`not_found`, `is_csv_header=True`), retrieves multiline CSV spans (`rec.physical_line_start <= line_num <= rec.physical_line_end`), and preserves `data_row_index`.
- **`[EMAIL: <email_id>]` & `[SLACK: <message_id>]`:** Reuses `load_emails` and `load_slack`; retains attachments, thread IDs, and Slack messages with `thread_ts=None` (`SL-0051`).
- **`[DOC: ...]`:** Explicitly returns `"unsupported"` (`owner="developer-a"`), never fabricating document verification.

---

## 4. Contradiction Candidate Logic (`contradictions.py`)

- Strictly scoped to the explicitly passed `EvidenceStore` or `evidence_ids` list (returning `missing_evidence_ids` safely without scanning external pools).
- **Comparable Subject Grouping (`_extract_subject_key`):** Matches across sources anchored on shared explicit `subject_key`/`subject_id`, record IDs (`txn_id`, `payout_id`, `strike_id`, `override_id`, `incident_id`, `project_id`, `perm_id`), or directory entities (`employees`, `creators`, `agencies`, `channel_status`). Point-in-time stream events (`log`, `email`, `slack`) without shared record IDs map to distinct `event:<source_type>:<source_id>` subjects so sequential logs/messages do not generate false-positive contradictions.
- **Currency & Unit Guard:** Incompatible currency (`INR` vs `USD`) or unit (`seconds` vs `milliseconds`) pairs emit `UnassessedComparison` (`incompatible_currency`, `incompatible_unit`) rather than false contradictions.
- **Non-Adjudication:** Every candidate carries `status="candidate_contradiction"`, `adjudicated=False`, both original locators, and both timestamps, with explicit non-fraud / non-causal caveats.

---

## 5. Exact Test Results & Performance Observations

- **Complete Developer B Divisions 1–5 Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions -v`):**
  - Observed Run (`task-612`): **`Ran 46 tests in 16.246s` — `OK`** (Exit code `0`; `0` failed, `0` skipped: `38` Div 1–4 + `8` Div 5 tests).
- **Full Repository Auto-Discovery (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):**
  - Observed Run (`task-612`): `Ran 47 tests in 16.469s` — **`FAILED (errors=1)`** (Exit code `1`), caused solely by Developer C's untouched `tests/test_llm_infrastructure.py` (`ModuleNotFoundError: No module named 'pytest'`).
- **Live Verification & Contradiction Scan Latency (MWI Dataset):**
  - `[SQL: payouts:PAY-8001]`: `0.1474s` | `[LOG: gifting_events.csv:2]`: `0.1238s` | `[EMAIL: EM-0018]`: `0.0385s` | `[SLACK: SL-0051]`: `0.0143s`
  - Contradiction scan across `201` ingested timeline/evidence items (`EMP-001` + `CR-601`): `0.0022s`, `0` false contradictions.
- **Raw SQLite Immutability:** `mwi_enterprise.db` SHA-256 = `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51`.

---

## 6. Known Limitations, A/C Integration & Next Stage

1. **A/C Adapter Contracts Deferred to Division 6:** Developer B's internal `EvidenceRecord` (`to_c_evidence_dict()` projection helper included), `ToolResponse`, `verify_source_locator`, and `verify_structured_claims` await thin Pydantic `ToolResult` / `VerifyClaimsInput(claims, store)` wrapper integration with Developer C and `[DOC: ...]` delegation with Developer A.
2. **Provisional CSV Locator (`INT-07`) & Shared Contracts:** Physical line `1` (header) / line `2` (first data row) convention and `packages/contracts/*` remain provisional until A/B/C team convergence.
3. **Environment Proxy Restriction:** `.venv` lacks `pytest` and `langchain_core` (`HTTP 407`), blocking full-repository auto-discovery cleanly on `tests/test_llm_infrastructure.py`.
4. **Recommended Next Stage:** Proceed to **Division 6 (A/B/C Integration, Thin C/Pydantic Adapters, Contract Convergence & End-to-End Hardening)** after user review and explicit authorization to commit Division 4–5 milestones.
