# Developer B — Division 4 Exhaustive Test Report

**Scope:** Entity Resolution (`core/entities/resolve.py`) and Cross-Source Timeline Engine (`core/entities/timeline.py`)  
**Workspace:** `Developer B/` (project root)  
**Git Baseline:** `bebbc61aac84b918eed691d2c8ae71b25b484463` (`developer-b`), 18 staged files preserved untouched  

---

## 1. Test Objectives

Exhaustively validate Division 4 across:
1. Duplicate/conflicting identity signals (shared email, shared Slack handle, duplicate display name with conflicting corporate identifiers, explicit cross-field conflicts such as matching creator ID paired with a conflicting email).
2. False-merge prevention vs false non-merge behavior across canonical IDs, normalized aliases, and weak display-name candidates.
3. Missing/unknown identifiers and strict record-type vs entity-type discrimination (`txn_id` / `payout_id` / `msg_id` / `event_id` rejected from entity resolution, entity IDs resolved deterministically).
4. Timeline construction across SQL tables, emails, Slack messages, and logs: UTC chronological ordering, deterministic tie-breaking, duplicate event suppression, alias deduplication when a caller supplies multiple aliases for one entity, and pagination beyond the default page limit (`200`, up to `500`, and `offset > total`).

---

## 2. Pre-Fix Reproductions & Defects Fixed

Reproducible failing tests were written in `tests/test_entities.py` and `tests/test_timeline.py` and run prior to modifying production code (`tests.test_entities tests.test_timeline -v`: `Ran 7 tests`, `FAIL=2`).

### `DEF-DIV4-01` — Truncation Before Ambiguity Check When `max_candidates=1`
- **File:** `core/entities/resolve.py`
- **Root Cause:** `resolve_entity_identity` sliced `name_candidates` by `limit` (`max(1, int(max_candidates))`) *before* computing `canonical_identities`. For an ambiguous display name like `"Kiran Verma"` with two distinct corporate identities and `max_candidates=1`, only one candidate survived into `canonical_identities`, misclassifying the resolution status as `"candidate"` instead of `"ambiguous"`.
- **Fix:** Compute `canonical_identities` over the full `name_candidates` list before truncating `name_candidates` to `limit`, preserving accurate `"ambiguous"` status signaling regardless of candidate page limit.

### `DEF-DIV4-02` — Duplicate `entity_profiles` Entries for Multi-Alias Requests
- **File:** `core/entities/timeline.py`
- **Root Cause:** When `build_entity_timeline` received multiple raw forms/aliases for the same resolved entity (e.g. `["EMP-001", "emp-001", "U-001", "emp-001@company.com"]` or duplicate keys across `creator`/`employee` tables), `entity_profiles.append(...)` executed unconditionally for each resolved lookup rather than only when `is_new_target` was true.
- **Fix:** Guard `entity_profiles.append(...)` with `if is_new_target:` while still recording all unique `resolved_target` IDs and normalizing `target_entities` cleanly.

---

## 3. Commands & Verification Results

1. **Pre-Fix Failing Reproduction (`tests.test_entities tests.test_timeline -v`):**
   - Result: `Ran 7 tests`, `FAILED (failures=2)` (`max_candidates=1` returned `'candidate'` instead of `'ambiguous'`; `entity_profiles` duplicated `'EMP-001'` 3x).
2. **Post-Fix Affected Division 4 Suite (`python -m unittest tests.test_entities tests.test_timeline -v`):**
   - Result: `Ran 7 tests in 17.468s — OK` (`EXIT_CODE=0`).
3. **Full Developer B Regression Suite after Batch 4 (`67` tests, `task-1123`):**
   - Result: `Ran 67 tests in 41.901s — OK` (`EXIT_CODE=0`, zero failures, zero skips).

---

## 4. Coverage Summary

- **`tests/test_entities.py` (`test_exhaustive_div4_false_merge_false_non_merge_weak_signals_and_record_types`):**
  - Verifies shared email across disparate entities does not force a merge into one canonical entity, shared handle ambiguity, conflicting email vs valid `CRE-` ID returns `"conflict"`, `max_candidates=1` preserves `"ambiguous"` status, empty/unknown queries return clean `"unresolved"`, and transaction/payout/message/event record IDs are blocked from entity resolution (`invalid_entity_type` / non-merged).
- **`tests/test_timeline.py` (`test_exhaustive_div4_pagination_beyond_200_alias_dedup_and_bounds`):**
  - Verifies multi-alias input deduplicates `target_entities` and `entity_profiles`, fetches `>500` live timeline rows without losing events across sequential `offset` pages, verifies strict cross-page disjointness and monotonic UTC ordering (`(timestamp_utc, source_type, record_id)`), checks `limit=9999` clamp to `500`, and confirms empty slice behavior for `offset > total`.

---

## 5. Limitations Observed

- Record-level `event_id`/`msg_id` tie-breaking relies on stable `(timestamp_utc, source_type, record_id)` ordering when two logs or emails share an identical second-level UTC timestamp; no sub-second source ordering exists in datasets lacking millisecond precision.
- Entity resolution intentionally remains conservative on identical display names paired with distinct emails or corporate IDs (`"ambiguous"` rather than auto-merging), requiring caller or investigator confirmation.
