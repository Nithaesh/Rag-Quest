# Division 4 Final Review — Deterministic Entity Resolution & Cross-Source Timelines

**Project:** MWI Investigator — RAG-Quest 2026 (`Developer B/`)  
**Branch / Base:** `developer-b` (HEAD `bcee2ad`), audit patch preserved intact  
**Verdict:** **PASS WITH LIMITATIONS**  

---

## 1. Executive Verdict

All Division 4 modules ([`core/entities/resolve.py`](../core/entities/resolve.py), [`core/entities/timeline.py`](../core/entities/timeline.py), [`core/entities/__init__.py`](../core/entities/__init__.py)), structured-tool integrations ([`resolve_entity`](../core/structured/tools.py) and [`build_timeline`](../core/structured/tools.py)), and tests ([`tests/test_entities.py`](../tests/test_entities.py), [`tests/test_timeline.py`](../tests/test_timeline.py)) are implemented and passing **`38/38` Developer B unit and live-dataset integration tests** (`0` skipped, `0` failed). External Developer A/C `ToolResult` / `extra="forbid"` runtime wiring, PyPI-blocked environment packages (`pytest`, `langchain_core`), and formal `INT-07` CSV locator sign-off remain **limitations deferred to Division 6 integration**.

---

## 2. Implemented Modules & Architecture

| File | Purpose | Key Exported Symbols |
| :--- | :--- | :--- |
| [`core/entities/resolve.py`](../core/entities/resolve.py) | 3-tier deterministic entity/identifier resolver and per-call cross-source lookup indexer | `resolve_entity_records`, `build_structured_data_index`, `extract_canonical_ids_from_text`, `EntityResolutionResult`, `EntityCandidate`, `RelatedEntityLink`, `StructuredDataIndex` |
| [`core/entities/timeline.py`](../core/entities/timeline.py) | Cross-source UTC chronological timeline engine preserving unparsed/ambiguous events | `build_entity_timeline`, `TimelineBuildResult`, `TimelineEvent` |
| [`core/entities/__init__.py`](../core/entities/__init__.py) | Public package surface for Division 4 entity/timeline APIs | Exports all `resolve.py` and `timeline.py` public models and functions |
| [`core/structured/tools.py`](../core/structured/tools.py) | Standard `ToolResponse` wrappers exposing Division 4 capabilities cleanly | Added `resolve_entity`, `build_timeline` (lazy import of `core.entities` avoids circular import with `core.structured`) |
| [`core/structured/__init__.py`](../core/structured/__init__.py) | Package convenience re-exports | Added `"resolve_entity"`, `"build_timeline"` |
| [`tests/test_entities.py`](../tests/test_entities.py) | Deterministic tier, normalization, ambiguity, conflict, and record-separation suite | `TestEntityResolutionRealDataset`, `TestEntityResolutionAmbiguityAndConflicts` (`3` test methods) |
| [`tests/test_timeline.py`](../tests/test_timeline.py) | Timestamp policy, tie-breaking, Slack `thread_ts=None`, CSV multiline, and live dataset suite | `TestTimelineSyntheticEdgeCases`, `TestTimelineRealDataset` (`2` test methods) |
| [`docs/handoff.md`](./handoff.md) | Appended Section 6 mapping `resolve_entity` / `build_timeline` to Developer C contracts | Preserved historical Divisions 1–3 audit notes untouched |

### Architecture & Indexing Strategy
- **Single Read-Only Connection + Single-Pass Parsing:** `build_structured_data_index` opens one short-lived read-only `DuckDBStore` connection to read all `11` tables and snapshot metadata, reuses Division 2 loaders (`iter_log_records`, `load_emails`, `load_slack`), and extracts canonical tokens (`EMP-`, `CR-`, `AG-`, `U-`, `VWR-`, `TXN-`, `PAY-`, `STR-`, `OVR-`, `INC-`, `PRJ-`, `PERM-`), emails, and IPv4s in a single compiled regex pass (`extract_canonical_ids_from_text`).
- **No Global Stale Cache:** Indexes are constructed per request (or explicitly passed via `index: StructuredDataIndex`), preventing stale cross-investigation leakage.

---

## 3. Data Contracts, Resolution Tiers & Ambiguity Rules

### 3.1 `EntityResolutionResult` Contract
Every call preserves: `original_query`, `normalized_query`, `original_source_id`, `resolved_entity_id`, `entity_type`, `is_record_identifier`, `resolution_status` (`"resolved" | "ambiguous" | "candidate" | "unresolved" | "conflict"`), `resolution_tier`, `resolution_method`, `classification`, `reason`, `canonical_attributes`, `linked_identifiers`, `related_entities`, `source_references`, `ambiguity_details`, `candidate_matches`, and `provenance`. No ungrounded numeric confidence scores are fabricated.

### 3.2 Three Deterministic Tiers (No Fuzzy Auto-Merging)
1. **Tier 1 — Exact Canonical IDs (`tier1_canonical_id`):**
   - Primary Entities: `EMP-xxx` (`employees`), `CR-xxx` (`creators`), `AG-xxx` (`agencies`), `U-xxx` (`slack/users.json`), `VWR-xxx` (`transactions` & `gifting_events.csv`).
   - Distinct Record / Event IDs (`is_record_identifier=True`): `TXN-xxxxx` (`transaction_record`), `PAY-xxxx` (`payout_record`), `STR-xxx` (`dmca_strike_record`), `OVR-xxx` (`fraud_override_record`), `INC-xxxx-xxx` (`incident_record`), `PRJ-xx` (`project_record`), `PERM-xxxx` (`role_permission_record`).
   - Record IDs **never merge** into actors/recipients: e.g., `PAY-8001` separates `CR-601` (`payout_recipient_creator`) from `EMP-040` (`payout_approver_employee`) inside `related_entities`.
2. **Tier 2 — Verified Unique Identifiers (`tier2_verified_unique`):**
   - Case- and whitespace-normalized `email` (`employees.email`, `agencies.contact_email`, `slack/users.json:email`).
   - Case-, whitespace-, and optional leading-`@`-normalized creator `handle` (`creators.handle`).
   - Cross-checked `slack_user.user_id` -> `employees.emp_id` (promoted to `"employee"` **only** when `emp_id` exists uniquely, no duplicate Slack user claims the same `emp_id`, and emails agree).
3. **Tier 3 — Contextual / Weak Candidates (`tier3_candidate`):**
   - Display/person/agency names (`employees.name`, `agencies.name`, `slack_users.name` / `display_name`, conservative substrings >= 3 chars) and IP addresses (`workstation_ip`, `actor_ip`, `viewer_ip`, `ip`).
   - **Never auto-resolved (`resolved_entity_id = None`):** returns `status="candidate"` (single weak match) or `status="ambiguous"` (multiple distinct underlying identities), with explicit warning notes requiring canonical ID or timestamp corroboration.

### 3.3 Ambiguity & Conflict Guarantees
- Duplicate emails, duplicate creator handles, or duplicate distinct display names return `resolution_status="ambiguous"` with all matching rows listed in `candidate_matches` (zero arbitrary first-match selection).
- Conflicting mappings (e.g., Slack `user_id` references `emp_id` whose email disagrees with `employees.email`) return `resolution_status="conflict"`.

---

## 4. Cross-Source Timeline Policy & Supported Sources

### 4.1 Supported Source Families (`build_entity_timeline`)
1. **SQLite / DuckDB Tables (`source_type="sql"`):** `agencies` (`created_at`), `channel_status` (`updated_at`), `dmca_strikes` (`issued_at`), `fraud_overrides` (`created_at`), `incidents` (`detected_at` + `notified_at` emitted as separate events), `payouts` (`paid_at`), `projects` (`target_date`), `role_permissions` (`granted_at` + optional `revoked_at`), `transactions` (`created_at`). Timeless tables (`employees`, `creators`) populate `entity_profiles`, never synthetic timestamps.
2. **All Six Log Files (`source_type="log"`):** Reuses Division 2 [`iter_log_records`](../core/structured/logs.py) across `auth_access.log`, `cloud_acl_audit.json`, `gifting_events.csv`, `moderation_audit.log`, `payment_gateway.csv`, and `rtmp_ingest.log`. Candidate IP links (`workstation_ip` -> `actor_ip`/`ip`) are tagged `matching_tier="tier3_candidate"` and `match_status="candidate"`.
3. **Emails (`source_type="email"`):** Reuses [`load_emails`](../core/structured/comms_loader.py); matches sender/recipients/cc (`email_participant`) and canonical IDs in subject/body (`email_canonical_id_mention`).
4. **Slack (`source_type="slack"`):** Reuses [`load_slack`](../core/structured/comms_loader.py); matches `emp_id`/`user_id` and canonical ID mentions in message text. **Missing `thread_ts` (`8/650` real root messages including `SL-0051`) is preserved cleanly:** message ordering uses `timestamp_utc` (`valid_utc`), while `thread_ts_status="missing"` and `is_thread_reply=False` remain explicit attributes.

### 4.2 Timestamp, Tie-Breaking & Citation Policies
- **Timestamp Partitioning:** Valid `valid_utc` / `normalized_to_utc` (including offset conversions such as `+05:30 -> Z`) enter chronologically ordered `events`. Records with `missing` (e.g., the `67` real `FROZEN`/`PENDING` payouts where `paid_at=None`), `ambiguous_no_tz` (naive), `invalid`, or `ambiguous_conflicting_timestamps` (disagreeing event timestamp keys) are **never fabricated or silently dropped**; they are retained separately in `unparsed_or_ambiguous_events`.
- **Deterministic Tie-Breaking:** Ordered by `(utc_dt, source_priority[email=0, slack=1, sql=2, log=3], source_locator, event_type, event_id)`.
- **Non-Causality:** `TimelineBuildResult.causality_note` explicitly states temporal ordering never establishes causality.
- **Canonical Locators Reused:** `[SQL: <table>:<pk>]`, `[LOG: <filename>:<physical_line_start>]` (provisional CSV line 1 = header, line 2 = first data row, plus `data_row_index`), `[EMAIL: <email_id>]`, and `[SLACK: <message_id>]`. Duplicate identical source event instances are collapsed via `(source_locator, event_type, timestamp_raw)` while merging `matched_entity_ids`.

---

## 5. Exact Test & Verification Results

### 5.1 Pre-Doc Final Code Suite + Repository Discovery
- **Full Repository `unittest discover -s tests -v`:**
  - `Ran 39 tests in 27.341s` — `FAILED (errors=1)` (Exit code `1`)
  - `38` Developer B tests passed; `1` collection error in Developer C's untouched `tests/test_llm_infrastructure.py` (`ModuleNotFoundError: No module named 'pytest'`).
- **Complete Developer B Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_profile tests.test_duckdb_store tests.test_logs tests.test_comms_loader tests.test_sql_validation tests.test_entities tests.test_timeline -v`):**
  - `Ran 38 tests in 20.745s` — **`OK`** (Exit code `0`, `0` skipped, `0` failed):
    - `tests.test_profile`: `12` ok
    - `tests.test_duckdb_store`: `9` ok
    - `tests.test_logs`: `3` ok
    - `tests.test_comms_loader`: `2` ok
    - `tests.test_sql_validation`: `7` ok (`43` adversarial SQL sub-cases + live interruption + CTE aggregate provenance)
    - `tests.test_entities`: `3` test methods covering all `20` entity-resolution requirements
    - `tests.test_timeline`: `2` test methods covering all `25` cross-source timeline requirements
- **Raw SQLite Database Immutability:** `compute_file_sha256('data/raw/mwi_dataset/database/mwi_enterprise.db')` remained `758ad230b711a726574754c3130b66513473bbc33cd43f1d437e4557e08cfe51` before and after all tests and benchmarks.

### 5.2 Measured Performance Observations (Live MWI Dataset)
Benchmarking on the real MWI dataset (`11` tables, `48,000` log records, `200` emails, `650` Slack messages):
- SQLite-only / Slack-only entity lookup (`EMP-020`, `include_log_candidates=False`): `0.149s`
- Full cross-source index construction (`build_structured_data_index`, including all `48,000` log lines): `1.846s`
- Indexed IP candidate resolution (`10.42.10.36`): `0.0016s`
- Indexed multi-entity timeline build (`EMP-001` + `CR-601` -> `439` chronological + `1` unparsed payout): `0.1182s`
- Fresh unindexed multi-entity timeline build (`EMP-001` + `CR-601`): `2.239s`

### 5.3 Defects Found and Fixed During Division 4
1. **`DIV4-01` (Medium — Module Coupling):** Top-level `core.entities` import in `core/structured/tools.py` triggered a circular import when importing `core.entities` first. Fixed cleanly via `if TYPE_CHECKING:` + local imports inside `resolve_entity` and `build_timeline`.
2. **`DIV4-02` (Low — False Ambiguity on Single Person Display Name):** A single employee appearing in both `employees` and `slack/users.json` with identical name previously counted as `2` name hits (`ambiguous`). Fixed by deduplicating verified `(slack_user -> emp_id)` canonical pairs before classifying Tier 3 `"candidate"` vs `"ambiguous"`.
3. **`DIV4-03` (Medium — Regex & Conflict-Check Bottleneck):** Scanning `12` separate regexes per log/email/Slack string plus re-parsing single-timestamp log fields caused fresh timeline builds to take `25.778s`. Consolidated canonical ID scanning into single-pass `extract_canonical_ids_from_text` and added a fast path to `_check_log_timestamp_conflicts`, cutting fresh timeline execution to `2.239s` (~11.5x speedup).

---

## 6. Limitations, Cross-Team Integration Status & Next Stage

1. **A/C Adapter Pending Division 6:** Developer C's `ToolResult` / `Evidence` Pydantic models and `ResolveEntityInput` / `BuildTimelineInput` (`extra="forbid"`) live on `origin/developer-c/llm-foundation`. Primary parameter names (`name_or_id`, `entity_ids`, `start`, `end`) match C's inputs, while thin `ToolResponse -> ToolResult` adapters remain deferred to Division 6.
2. **Provisional CSV Locator (`INT-07`) & Shared `source_type` Taxonomy:** B emits `source_type` values `"sql"`, `"log"`, `"email"`, `"slack"` in timeline events while preserving physical CSV line locators (`header=1`, `row 0 = line 2`) alongside `data_row_index`; final team convergence in `packages/contracts/` awaits A/B/C alignment and Pydantic in `.venv`.
3. **Environment Proxy Constraint:** `.venv` lacks `pytest` and `langchain_core` (`HTTP 407` PyPI block), causing Developer C's `tests/test_llm_infrastructure.py` to error under `unittest discover`.
4. **Recommended Next Stage:** Proceed to **Division 5 (Evidence Store, Citation Verification & Aggregate Provenance)** inside `core/evidence/` once user approval and any requested Git checkpoint are confirmed.
