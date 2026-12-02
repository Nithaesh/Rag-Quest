# Developer B — Division 5 Exhaustive Test Report

**Scope:** Evidence Store (`core/evidence/store.py`), Source Locator Verification (`core/evidence/verify.py`), Derivation Provenance (`core/evidence/provenance.py`), and Contradiction Candidates (`core/evidence/contradictions.py`)  
**Workspace:** `Developer B/` (project root)  
**Git Baseline:** `bebbc61aac84b918eed691d2c8ae71b25b484463` (`developer-b`), 18 staged files preserved untouched  

---

## 1. Test Objectives

Exhaustively validate Division 5 across:
1. All public `EvidenceStore` APIs: `list_records` filtering (`source_type`, `evidence_category`, `entity_id`), limit clamping (`[1, 500]`), offset pagination, `missing_evidence_ids`; `export_snapshot_json` UTF-8 round-trip & nested directory creation; `add_from_timeline_event` duplicate merging and `verification_status` upgrade; `add_from_tool_response` no-ops on failed or non-evidence tools (`get_schema_cards`); explicit `ValueError` guards on invalid categories/IDs and synthetic ID collisions.
2. Structured locator verification edges: SQL composite-key arity mismatch & empty key component (`unsupported`), missing SQL rows/tables (`not_found`), malformed non-bracketed locators & non-positive log lines (`malformed`), CRLF log lines (`verified`), and `verify_structured_claims` across `all_locators_verified`, `partially_verified`, `locators_unverified`, and `no_structured_locators`.
3. Provenance & `Decimal` safety: `sanitize_parameters` secret redaction (`param_names` tokens and `Bearer ` strings), `build_derivation_provenance` pagination past end of keys (`keys_offset >= total`), `empty_result` aggregate state, and `ValueError` rejections for `NaN`, `Infinity`, and non-numeric inputs in `decimal_sum`/`decimal_avg`.
4. Contradiction candidate detection completeness and real MWI cross-source heterogeneity: scanning `EvidenceStore` pools exceeding `500` records without truncation, and ingesting live conflicting MWI records (`transactions:TXN-00013` `status="FAILED_REVERSAL"` vs `logs/payment_gateway.csv` `status="SUCCESS"`).

---

## 2. Pre-Fix Reproductions & Defects Fixed

Reproducible tests were added to `tests/test_evidence_store.py`, `tests/test_evidence_verify.py`, `tests/test_provenance.py`, and `tests/test_contradictions.py` prior to fixing `core/evidence/contradictions.py`.

### `DEF-DIV5-01` — Silent Truncation of `EvidenceStore` Scans Beyond `500` Records
- **File:** `core/evidence/contradictions.py`
- **Root Cause:** `detect_contradiction_candidates(evidence_pool)` called `evidence_pool.list_records(evidence_ids=evidence_ids, limit=500)` only once without paginating `offset`. When an `EvidenceStore` contained `520` source records with a contradicting record at index `515`, `detect_contradiction_candidates` scanned only `500` records (`AssertionError: 500 != 520` in `test_exhaustive_div5_store_over_500_records_not_truncated`) and missed the contradiction completely.
- **Fix:** Paginate `evidence_pool.list_records(evidence_ids=evidence_ids, limit=500, offset=offset)` across all pages until `listing["truncated"]` is false, scanning every matching record in the supplied pool while preserving `missing_evidence_ids` from the first page.

---

## 3. Commands & Verification Results

1. **Pre-Fix `DEF-DIV5-01` Reproduction (`tests.test_contradictions.TestContradictionCandidates.test_exhaustive_div5_store_over_500_records_not_truncated`):**
   - Result: `FAILED` (`AssertionError: 500 != 520`).
2. **Post-Fix Affected Division 5 Suite (`python -m unittest tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions -v`):**
   - Result: `Ran 12 tests in 5.839s — OK` (`EXIT_CODE=0`).
3. **Full Developer B Regression Suite after Batch 5 (`task-1208`):**
   - Command: `.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline tests.test_evidence_store tests.test_evidence_verify tests.test_provenance tests.test_contradictions tests.test_semantic_and_workflows -v`
   - Result: **`Ran 71 tests in 41.643s — OK`** (`EXIT_CODE=0`, `0` failures, `0` errors, `0` skips).

---

## 4. Real-Dataset Heterogeneous Contradiction Verification

- Ingested live MWI `[SQL: transactions:TXN-00013]` (`run_validated_sql`, `status="FAILED_REVERSAL"`) and `[LOG: payment_gateway.csv:46]` (`search_logs`, `status="SUCCESS"`) into a shared `EvidenceStore`.
- `detect_contradiction_candidates(pool)` emitted a non-adjudicated `ContradictionCandidate` on `subject_key="txn_id:TXN-00013"`, `field_name="status"`, `status="candidate_contradiction"`, `adjudicated=False`, `{value_a, value_b} = {"FAILED_REVERSAL", "SUCCESS"}`, preserving read-only MWI immutability.

---

## 5. Limitations Observed

- `EvidenceStore._records` keeps records in memory without a hard total-store cap; long multi-thousand-record investigations remain bounded via `list_records(limit=..., offset=...)` and `MAX_CONTENT_CHARS=4000` per record.
- `[DOC: <filename>#p<page>]` citation locators remain `unsupported` (`owner="developer-a"`) and must be routed to Developer A during Division 6 integration.
