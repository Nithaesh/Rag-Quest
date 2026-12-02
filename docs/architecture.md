# MWI Investigator — Architecture (Developer B View)

## Status Labels Used in This Document

Every component in this architecture is labeled with one of four statuses:

- **Existing and verified** — Verified directly in the workspace or raw MWI dataset during Division 1.
- **Implemented in Division 1** — Built and tested inside `Developer B/` during Division 1.
- **Proposed for a later division** — Planned for Divisions 2–6; not implemented yet.
- **Unverified** — External to Developer B (e.g., Developer A / Developer C repositories or contracts not yet inspected).

---

## 1. Overall MWI Investigator Workflow

```text
RAW MWI DATASET (Read-Only: SQLite, Logs, Emails, Slack, Documents)   [Existing and verified]
        │
        ├──► Developer A: Document Parsing, Chunking, Embeddings, Vector Retrieval  [Unverified]
        │
        ├──► Developer B: Structured & Cross-Source Intelligence
        │       ├── Division 1: Read-Only Dataset Profiler & Data Dictionary        [Implemented in Division 1]
        │       ├── Division 2: DuckDB Store, Log Parsers, Email/Slack Loaders      [Proposed for a later division]
        │       ├── Division 3: Schema Cards, NL-to-SQL, AST Validation & Safe Exec [Proposed for a later division]
        │       ├── Division 4: Deterministic Entity Resolution & UTC Timelines     [Proposed for a later division]
        │       └── Division 5: Structured Evidence, Citation & Aggregate Provenance[Proposed for a later division]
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
| **Developer B** | SQLite profiling, DuckDB analytical storage, structured ingestion (logs, emails, Slack), schema cards, NL-to-SQL & AST validation, deterministic entity resolution, UTC timelines, structured evidence & query/aggregate provenance | **Implemented in Division 1** (profiler only); remaining components **Proposed for a later division** |
| **Developer C** | Agent orchestration, LLM reasoning, tool registry, investigation workflow, hypotheses, claim-level semantic grounding, final report generation, main UI | **Unverified** (codebase not present in workspace) |

---

## 4. Proposed Structured-Data Pipeline (Developer B)

1. **Division 1 — Read-Only Profiling (`core/structured/profile.py`, `scripts/profile_dataset.py`)** `[Implemented in Division 1]`
   - Recursively inventories files, detects formats conservatively, profiles SQLite read-only (`?mode=ro` + `PRAGMA integrity_check` / `foreign_key_check`), inspects CSV/JSON/JSONL/text logs and file-level document metadata (conservative PDF page-count/text-operator heuristics and DOCX XML presence only — not semantic extraction), and writes sanitized outputs to `data/profile/dataset_profile.json` and `data/profile/dataset_profile_summary.md`.
2. **Division 2 — Analytical Storage & Ingestion** `[Proposed for a later division]`
   - Attach/ingest SQLite tables into DuckDB (`data/store/`), implement physical-line-preserving log parsers (`auth_access.log`, `moderation_audit.log`, `rtmp_ingest.log`, `cloud_acl_audit.json`, `gifting_events.csv`, `payment_gateway.csv`), and build structured loaders for `emails/` and `slack/` preserving canonical IDs (`EM-xxxx`, `SL-xxxx`).
3. **Division 3 — Schema Cards & Safe SQL Tools** `[Proposed for a later division]`
   - Generate compact schema cards, validate SQL via AST inspection, enforce read-only execution with table/column allowlists and row/timeout limits, and expose `get_schema_cards`, `query_sql`, `run_validated_sql`, and `search_logs`.
4. **Division 4 — Entity Resolution & UTC Timelines** `[Proposed for a later division]`
   - Deterministic cross-source entity linking (`emp_id`, `creator_id`, `user_id`, email addresses, `workstation_ip` / `actor_ip`) without fuzzy auto-merging, plus UTC-normalised chronological timelines (`resolve_entity`, `build_timeline`).

---

## 5. Proposed Evidence & Provenance Pipeline

- **Canonical Citation Formats (`data/raw/mwi_dataset/README.md`)** `[Existing and verified]`
  - Documents: `[DOC: <filename>#p<page>]` (or section)
  - SQLite: `[SQL: <table>:<primary_key>]`
  - Logs: `[LOG: <filename>:<line_number>]`
  - Emails: `[EMAIL: <email_id>]`
  - Slack: `[SLACK: <message_id>]`
- **Structured Locator Verification & Contradiction Candidates (`core/evidence/`)** `[Proposed for a later division]`
  - Verify SQL primary keys, physical log line numbers (preserving 1-based physical lines in JSONL, CSV, and text logs), email IDs, and Slack message IDs (`verify_claims`), plus contradiction candidate detection within an active investigation evidence pool.
- **Aggregate Provenance Policy** `[Proposed for a later division]`
  - Derived SQL aggregates (`SUM`, `COUNT`, `AVG`) are never represented as raw table rows; future query results must retain exact SQL, safe parameters, source tables, result, database snapshot/hash, contributing record count, retrievable contributing keys/reference, and execution timestamp.

---

## 6. Shared Integration Contracts & Unresolved Design Decisions

Shared contract placeholders exist under `packages/contracts/` (`models.py`, `citations.py`, `source_identity.py`) `[Implemented in Division 1 as placeholders; schema Proposed for a later division]`.

### Compatibility Status
- **Developer A & Developer C repositories:** `[Unverified]` — neither codebase is present in this workspace, so tool signatures, Pydantic schemas, and citation payload formats remain unverified against A and C.

### Unresolved Design Decisions Requiring A/B/C Alignment
1. Exact JSON/Pydantic contract for tool responses (`query_sql`, `run_validated_sql`, `search_logs`, `resolve_entity`, `build_timeline`, `get_schema_cards`, `verify_claims`).
2. Unified `SourceRecord` / `EvidenceItem` identity schema shared between Developer A's semantic hits and Developer B's structured records for `emails` (`EM-xxxx`) and `slack` (`SL-xxxx`).
3. How CSV physical line numbers (`1` = header, `2` = first data row) vs data-row indices are formatted in `[LOG: <filename>:<line_number>]` citations.
4. How `slack/messages.json` rows with `null` `thread_ts` (8 of 650 messages, all `is_thread_reply=False`) are represented in timeline and thread reconstruction.
5. Whether `employees.workstation_ip` -> `cloud_acl_audit.json` / `auth_access.log` IP matching requires time-windowed confirmation before attributing an action to an employee.
6. Final `pyproject.toml` dependency alignment and Python runtime target (3.11 specified in baseline vs 3.12.0 installed locally).
