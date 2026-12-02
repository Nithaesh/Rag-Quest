# MWI Investigator — Architecture (Developer B View)

## Status Labels Used in This Document

Every component in this architecture is labeled with one of four statuses:

- **Existing and verified** — Verified directly in the workspace or raw MWI dataset.
- **Implemented in Divisions 1–5** — Built and verified inside `Developer B/`.
- **Proposed for Division 6** — Deferred to cross-developer A/B/C integration; not wired yet.
- **Unverified** — External to Developer B (e.g., Developer A / Developer C repositories or unexecuted shared LLM dependencies).

---

## 1. Overall MWI Investigator Workflow

```text
RAW MWI DATASET (Read-Only: SQLite, Logs, Emails, Slack, Documents)   [Existing and verified]
        │
        ├──► Developer A: Document Parsing, Chunking, Embeddings, Vector Retrieval  [Unverified]
        │
        ├──► Developer B: Structured & Cross-Source Intelligence
        │       ├── Division 1: Read-Only Dataset Profiler & Data Dictionary        [Implemented in Division 1 + Batch 1]
        │       ├── Division 2: DuckDB Store, Log Parsers, Email/Slack Loaders      [Implemented in Division 2]
        │       ├── Division 3: Schema Cards, NL-to-SQL, AST Validation & Safe Exec [Implemented in Division 3]
        │       ├── Division 4: Deterministic Entity Resolution & UTC Timelines     [Implemented in Division 4]
        │       └── Division 5: Structured Evidence, Citation & Aggregate Provenance[Implemented in Division 5]
        │
        └──► Developer C: Agent Orchestration, Claim Grounding, Report & UI         [Unverified]
```

---

## 2. Raw Data Sources (`data/raw/mwi_dataset/`)

| Source Category | Actual Files Verified | Format(s) | Status |
| :--- | :--- | :--- | :--- |
| Enterprise SQLite DB | `database/mwi_enterprise.db` | SQLite 3 (11 tables, 0 views) | Existing and verified |
| Operational & Security Logs | `logs/auth_access.log`, `logs/cloud_acl_audit.json`, `logs/gifting_events.csv`, `logs/moderation_audit.log`, `logs/payment_gateway.csv`, `logs/rtmp_ingest.log` | Mixed `[TAG] k=v` + syslog text logs, JSONL, CSV | Existing and verified |
| Corporate Emails | `emails/emails.json`, `emails/attachments/*.txt` (2 files) | JSON array + UTF-8 text attachments | Existing and verified |
| Slack Exports | `slack/channels.json`, `slack/users.json`, `slack/messages.json` | JSON arrays | Existing and verified |
| Documents | 30 files under `documents/` (20 PDF, 5 DOCX, 3 MD, 2 TXT) | PDF, DOCX, Markdown, TXT | Existing and verified |
| Dataset README | `README.md` | Markdown | Existing and verified |

---

## 3. Three-Developer Responsibility Distribution

| Developer | Owned Responsibilities | Status |
| :--- | :--- | :--- |
| **Developer A** | PDF/DOCX extraction, chunking, embeddings, vector retrieval, semantic search, document citation resolution (`[DOC: filename#p<page>]`), optional semantic indexing of emails/Slack | **Unverified** (codebase not present in workspace) |
| **Developer B** | SQLite profiling, DuckDB analytical storage, structured ingestion (logs, emails, Slack), schema cards, NL-to-SQL & AST validation, deterministic entity resolution, UTC timelines, structured evidence & query/aggregate provenance | **Implemented in Divisions 1–5** (standalone verified; A/B/C Division 6 wiring **Proposed for Division 6**) |
| **Developer C** | Agent orchestration, LLM reasoning, tool registry, investigation workflow, hypotheses, claim-level semantic grounding, final report generation, main UI | **Unverified** (`core/llm/` deps uninstalled offline; agent repo external) |

---

## 4. Structured-Data Pipeline (Developer B)

1. **Division 1 — Read-Only Profiling (`core/structured/profile.py`, `scripts/profile_dataset.py`)** `[Implemented in Division 1]`
   - Recursively inventories files, detects formats conservatively (with UTF-8 BOM, CSV corruption, and ISO offset/naive timezone checks), profiles SQLite read-only (`?mode=ro` + `PRAGMA integrity_check` / `foreign_key_check`), inspects CSV/JSON/JSONL/text logs and file-level document metadata (conservative PDF page-count/text-operator heuristics and DOCX XML presence only — not semantic extraction), and writes sanitized outputs to `data/profile/dataset_profile.json` and `data/profile/dataset_profile_summary.md`.
2. **Division 2 — Analytical Storage & Ingestion (`duckdb_store.py`, `logs.py`, `comms_loader.py`, `schema.py`)** `[Implemented in Division 2]`
   - Atomically imports all 11 SQLite tables into DuckDB (`3,299` rows, `22,927` cells verified with parity checks), implements physical-line-preserving log parsers (`auth_access.log`, `moderation_audit.log`, `rtmp_ingest.log`, `cloud_acl_audit.json`, `gifting_events.csv`, `payment_gateway.csv`), and provides structured loaders for `emails/` and `slack/` preserving canonical IDs (`EM-xxxx`, `SL-xxxx`) and `8` `null` `thread_ts` messages.
3. **Division 3 — Schema Cards & Safe SQL Tools (`schema.py`, `validate.py`, `nl2sql.py`, `tools.py`)** `[Implemented in Division 3]`
   - Generates grounded schema cards, validates SQL via lexical + `sqlglot` AST inspection, enforces read-only execution with table/column allowlists and row/timeout limits (`conn.interrupt()`), and exposes `get_schema_cards`, `query_sql` (deterministic pattern planner + `generator_fn` hook), `run_validated_sql`, and `search_logs`.
4. **Division 4 — Entity Resolution & UTC Timelines (`core/entities/resolve.py`, `timeline.py`)** `[Implemented in Division 4]`
   - Deterministic 3-tier cross-source entity linking (`emp_id`, `creator_id`, `user_id`, email addresses, `workstation_ip` / `actor_ip`) without fuzzy auto-merging, plus UTC-normalised chronological timelines segregating missing/naive/invalid/conflicting timestamps (`resolve_entity`, `build_timeline`).

---

## 5. Evidence & Provenance Pipeline

- **Canonical Citation Formats (`data/raw/mwi_dataset/README.md`)** `[Existing and verified]`
  - Documents: `[DOC: <filename>#p<page>]` (or section — Developer A ownership)
  - SQLite: `[SQL: <table>:<primary_key>]`
  - Logs: `[LOG: <filename>:<line_number>]`
  - Emails: `[EMAIL: <email_id>]`
  - Slack: `[SLACK: <message_id>]`
- **Structured Locator Verification & Contradiction Candidates (`core/evidence/`)** `[Implemented in Division 5]`
  - Verifies SQL single/composite primary keys, physical log line numbers (preserving 1-based physical lines in JSONL, CSV, and text logs), email IDs, and Slack message IDs (`verify_source_locator`, `verify_structured_claims`; returns `unsupported` for `[DOC:]`), plus evidence-pool-isolated non-adjudicated contradiction candidate detection (`detect_contradiction_candidates`).
- **Aggregate Provenance Policy** `[Implemented in Division 5]`
  - Derived SQL aggregates (`SUM`, `COUNT`, `AVG`) are never represented as raw table rows (`original_locator=None`, `source_references=[]`); query results retain exact SQL, safe scrubbed parameters, source tables, `Decimal`-exact sums/averages, database snapshot/hash, contributing record count, paginated contributing primary keys, and execution timestamp.

---

## 6. Shared Integration Contracts & Unresolved Design Decisions

Shared contract placeholders exist under `packages/contracts/` (`models.py`, `citations.py`, `source_identity.py`) `[Placeholders preserved for Division 6 schema alignment]`.

### Compatibility Status
- **Developer A & Developer C repositories:** `[Unverified]` — neither codebase is present in this workspace, so tool signatures, Pydantic schemas, and citation payload formats remain unverified against A and C.

### Unresolved Design Decisions Requiring A/B/C Alignment
1. Exact JSON/Pydantic contract for tool responses (`query_sql`, `run_validated_sql`, `search_logs`, `resolve_entity`, `build_timeline`, `get_schema_cards`, `verify_claims`).
2. Unified `SourceRecord` / `EvidenceItem` identity schema shared between Developer A's semantic hits and Developer B's structured records for `emails` (`EM-xxxx`) and `slack` (`SL-xxxx`).
3. How CSV physical line numbers (`1` = header, `2` = first data row) vs data-row indices are formatted in `[LOG: <filename>:<line_number>]` citations.
4. How `slack/messages.json` rows with `null` `thread_ts` (8 of 650 messages, all `is_thread_reply=False`) are represented in timeline and thread reconstruction.
5. Whether `employees.workstation_ip` -> `cloud_acl_audit.json` / `auth_access.log` IP matching requires time-windowed confirmation before attributing an action to an employee.
6. Final `pyproject.toml` dependency alignment and Python runtime target (3.11 specified in baseline vs 3.12.0 installed locally).
