# Developer B Workflow

## 1. Role & Ownership

Developer B owns **Structured and Cross-Source Intelligence** for MWI Investigator:
- Structured data profiling, DuckDB analytical storage, and log/email/Slack structured ingestion
- Schema cards, NL-to-SQL support, SQL AST validation, and safe read-only query execution
- Deterministic cross-source entity resolution and UTC-normalised chronological timelines
- Structured evidence verification, SQL/log provenance, aggregate provenance, and contradiction candidate generation

Developer B does **not** duplicate Developer A's PDF/DOCX vector retrieval or Developer C's agent orchestration and UI.

---

## 2. Six-Division Roadmap & Review Gates

| Division | Scope | Gate |
| :--- | :--- | :--- |
| **Division 1** | Foundation, Environment & Dataset Profiling | Review & User Approval |
| **Division 2** | Structured Storage (DuckDB) & Log/Comms Ingestion | Review & User Approval |
| **Division 3** | Schema Cards, NL-to-SQL & Safe SQL Validation/Execution | Review & User Approval |
| **Division 4** | Deterministic Entity Resolution & Cross-Source Timelines | Review & User Approval |
| **Division 5** | Evidence Store, Citation Verification & Aggregate Provenance | Review & User Approval |
| **Division 6** | A/B/C Integration, Hardening, Testing & Final Handoff | Review & User Approval |

No work on the next division begins until the current division's implementation, tests, inspection, formal report, and user approval are complete.

---

## 3. Git Workflow & Dataset Protection

- **Repository root:** `Developer B/` on branch `developer-b` tracking `origin/developer-b` (`https://github.com/Nithaesh/Rag-Quest.git`; pushes restricted to approved milestones and must not target `main` or other developers' branches).
- **Commits:** Allowed only after division/release validation and explicit release-gate pass. Never use destructive Git commands.
- **Read-only raw data:** `data/raw/mwi_dataset/` must never be modified, renamed, or committed.
- **Excluded artefacts:** `.env`, `.venv/`, `data/raw/mwi_dataset/`, `data/profile/*`, `data/store/*`, `*.db`, `*.sqlite*`, `*.duckdb*`, and `*.log` must remain excluded in `.gitignore`.

---

## 4. Testing Policy

- All divisions combine synthetic edge-case fixtures (which must never be treated as real MWI evidence) with independent read-only verification against `data/raw/mwi_dataset/`.
- Tests must be run after the final edit of each division, with exact commands and observed counts reported honestly.
- Profiler and ingestion outputs must never leak raw sensitive values (emails, IPs, message bodies) into summaries or committed files.

---

## 5. Integration Checkpoints & Implementation Window

- **Implementation Window:** 2 December 2026 08:00 to 3 December 2026 14:00 (30 hours total); no commits allowed after the deadline.
- **Integration Checkpoints:** Shared source identity, UTC timestamp conventions, citation formats, evidence models, and tool contracts (`query_sql`, `run_validated_sql`, `search_logs`, `resolve_entity`, `build_timeline`, `get_schema_cards`, `verify_claims`) must be aligned with Developer A and Developer C before Division 6 handoff.
