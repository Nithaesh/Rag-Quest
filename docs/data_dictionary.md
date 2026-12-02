# MWI Dataset — Division 1 Data Dictionary

Generated from read-only inspection of `data/raw/mwi_dataset/` (44 files, 10,896,280 bytes). All observed timestamps use strict UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`) spanning `2026-07-01T00:00:00Z` to `2026-11-25T23:59:59Z` (with `projects.target_date` extending to `2026-12-15T00:00:00Z`). No sensitive raw values or PII are included in this dictionary.

---

## 1. SQLite Database: `database/mwi_enterprise.db`

- **Engine / Access:** SQLite 3 (409,600 bytes), opened strictly read-only (`?mode=ro`)
- **Integrity:** `PRAGMA integrity_check` = `ok`, `PRAGMA foreign_key_check` = 0 violations
- **Tables:** 11 | **Views:** 0

### 1.1 Table Inventory & Row Counts

| Table | Rows | Primary Key | Nulls in Nullable Columns | Declared FKs |
| :--- | ---: | :--- | :--- | :--- |
| `agencies` | 12 | `agency_id` | None | None |
| `channel_status` | 120 | `creator_id` | `updated_by` (0 nulls) | `creator_id -> creators(creator_id)`, `updated_by -> employees(emp_id)` |
| `creators` | 120 | `creator_id` | `agency_id` (22 nulls) | `agency_id -> agencies(agency_id)` |
| `dmca_strikes` | 25 | `strike_id` | None | `creator_id -> creators(creator_id)` |
| `employees` | 60 | `emp_id` | `manager_id` (14 nulls) | None (see empirical self-FK below) |
| `fraud_overrides` | 15 | `override_id` | None | `creator_id -> creators(creator_id)`, `analyst_id -> employees(emp_id)` |
| `incidents` | 12 | `incident_id` | `notified_at` (0 nulls) | `owner_id -> employees(emp_id)` |
| `payouts` | 300 | `payout_id` | `approved_by` (67 nulls), `paid_at` (67 nulls) | `creator_id -> creators(creator_id)`, `approved_by -> employees(emp_id)` |
| `projects` | 15 | `project_id` | None | `lead_emp_id -> employees(emp_id)` |
| `role_permissions` | 120 | `perm_id` | `revoked_at` (111 nulls) | `emp_id -> employees(emp_id)` |
| `transactions` | 2,500 | `txn_id` | None | `creator_id -> creators(creator_id)` |

### 1.2 Columns, Types & Observed Formats

- **`agencies`** (`PK: agency_id`, ID format `AG-01`)
  - `agency_id` `TEXT` (PK), `name` `TEXT NOT NULL`, `contact_email` `TEXT NOT NULL`, `commission_pct` `REAL NOT NULL`, `created_at` `TEXT NOT NULL` (`2026-07-01T08:00:00Z`..`2026-08-05T15:20:00Z`)
- **`creators`** (`PK: creator_id`, ID format `CR-101`, `UNIQUE(handle)`)
  - `creator_id` `TEXT` (PK), `handle` `TEXT UNIQUE NOT NULL`, `tier` `TEXT NOT NULL`, `watch_hours_q3` `INTEGER NOT NULL`, `kyc_status` `TEXT NOT NULL`, `agency_id` `TEXT` (22 nulls), `ad_split_pct` `INTEGER NOT NULL`
- **`channel_status`** (`PK: creator_id`)
  - `creator_id` `TEXT` (PK), `is_live` `INTEGER NOT NULL`, `strike_count` `INTEGER NOT NULL`, `discovery_throttle_flag` `INTEGER NOT NULL DEFAULT 0`, `updated_by` `TEXT`, `updated_at` `TEXT NOT NULL` (`2026-10-01T15:42:38Z`..`2026-11-24T09:32:03Z`)
- **`dmca_strikes`** (`PK: strike_id`, ID format `STR-001`)
  - `strike_id` `TEXT` (PK), `creator_id` `TEXT NOT NULL`, `claimant` `TEXT NOT NULL`, `content_reference` `TEXT NOT NULL`, `issued_at` `TEXT NOT NULL` (`2026-07-05T10:06:08Z`..`2026-11-17T13:37:10Z`), `status` `TEXT NOT NULL`
- **`employees`** (`PK: emp_id`, ID format `EMP-001`, `UNIQUE(email)`)
  - `emp_id` `TEXT` (PK), `name` `TEXT NOT NULL`, `role` `TEXT NOT NULL`, `department` `TEXT NOT NULL`, `email` `TEXT UNIQUE NOT NULL`, `manager_id` `TEXT` (14 nulls), `workstation_ip` `TEXT NOT NULL`
- **`fraud_overrides`** (`PK: override_id`, ID format `OVR-101`)
  - `override_id` `TEXT` (PK), `creator_id` `TEXT NOT NULL`, `analyst_id` `TEXT NOT NULL`, `reason` `TEXT NOT NULL`, `created_at` `TEXT NOT NULL` (`2026-07-16T08:45:02Z`..`2026-11-16T11:30:00Z`)
- **`incidents`** (`PK: incident_id`, ID format `INC-2026-008`)
  - `incident_id` `TEXT` (PK), `title` `TEXT NOT NULL`, `severity` `TEXT NOT NULL`, `detected_at` `TEXT NOT NULL` (`2026-08-09T11:20:00Z`..`2026-11-14T21:14:00Z`), `notified_at` `TEXT` (`2026-08-09T11:45:00Z`..`2026-11-14T21:30:00Z`), `owner_id` `TEXT NOT NULL`
- **`payouts`** (`PK: payout_id`, ID format `PAY-8001`)
  - `payout_id` `TEXT` (PK), `creator_id` `TEXT NOT NULL`, `gross_inr` `REAL NOT NULL`, `platform_fee_inr` `REAL NOT NULL`, `net_inr` `REAL NOT NULL`, `status` `TEXT NOT NULL`, `approved_by` `TEXT` (67 nulls), `paid_at` `TEXT` (67 nulls, range `2026-07-05T08:49:07Z`..`2026-11-24T04:23:37Z`)
- **`projects`** (`PK: project_id`, ID format `PRJ-01`)
  - `project_id` `TEXT` (PK), `name` `TEXT NOT NULL`, `lead_emp_id` `TEXT NOT NULL`, `department` `TEXT NOT NULL`, `status` `TEXT NOT NULL`, `target_date` `TEXT NOT NULL` (`2026-08-30T00:00:00Z`..`2026-12-15T00:00:00Z`)
- **`role_permissions`** (`PK: perm_id`, ID format `PERM-0001`)
  - `perm_id` `TEXT` (PK), `emp_id` `TEXT NOT NULL`, `permission_scope` `TEXT NOT NULL`, `granted_at` `TEXT NOT NULL` (`2026-07-01T00:00:00Z`..`2026-10-13T01:48:19Z`), `revoked_at` `TEXT` (111 nulls, range `2026-09-01T00:00:00Z`..`2026-11-18T08:15:00Z`)
- **`transactions`** (`PK: txn_id`, ID format `TXN-00001`, viewer format `VWR-1003`)
  - `txn_id` `TEXT` (PK), `viewer_id` `TEXT NOT NULL`, `creator_id` `TEXT NOT NULL`, `item_type` `TEXT NOT NULL`, `amount_inr` `REAL NOT NULL`, `status` `TEXT NOT NULL`, `created_at` `TEXT NOT NULL` (`2026-10-01T01:08:50Z`..`2026-11-25T22:29:20Z`)

### 1.3 Relationships Classification

- **Declared relationships (12):** All `REFERENCES` constraints listed in Section 1.1 above (`PRAGMA foreign_key_check` = 0 violations).
- **Empirically verified relationships (5):**
  - `employees.manager_id -> employees.emp_id` (46 / 46 non-null rows matched)
  - `channel_status.creator_id <-> creators.creator_id` (1:1 shared PK) and `dmca_strikes.creator_id`, `fraud_overrides.creator_id`, `payouts.creator_id`, `transactions.creator_id` -> `channel_status.creator_id` (100% matched)
- **Cross-source candidate relationships (to verify in Divisions 2 & 4):**
  - `employees.emp_id` <-> `slack/users.json:emp_id`, `auth_access.log`, `moderation_audit.log`
  - `employees.email` <-> `emails/emails.json`, `slack/users.json:email`, `auth_access.log`
  - `employees.workstation_ip` <-> `auth_access.log`, `cloud_acl_audit.json:actor_ip`, `moderation_audit.log`
  - `creators.creator_id` <-> `gifting_events.csv:creator_id`, `moderation_audit.log`, `rtmp_ingest.log`
  - `transactions.txn_id` <-> `payment_gateway.csv:txn_id`
  - `incidents.incident_id` <-> `rtmp_ingest.log` (`incident=` key)

---

## 2. Log Sources (`logs/`)

| File | Actual Format | Lines / Records | Timestamp Field & Range (UTC) | Key / Schema Fields Discovered | Citation Locator |
| :--- | :--- | ---: | :--- | :--- | :--- |
| `auth_access.log` | Plain text log (`mixed_kv_and_prose`: 3,000 `[AUTH]` k=v + 2,000 syslog `vpn-gw-01`/`pam_unix`) | 5,000 lines | Leading ISO-UTC (`2026-07-01T00:54:57Z`..`2026-11-25T23:55:34Z`) | k=v keys: `emp_id`, `host`, `ip`, `method`, `role`, `status`; prose lines carry `EMP-xxx`, email/user, workstation IP | 1-based physical line number |
| `cloud_acl_audit.json` | JSON Lines (JSONL; `.json` extension) | 8,000 lines | `timestamp_utc` (`2026-07-01T00:20:05Z`..`2026-11-25T23:50:30Z`) | `action`, `actor_ip`, `details`, `resource`, `status`, `timestamp_utc` | 1-based physical line number |
| `gifting_events.csv` | CSV (1 header + 10,000 rows) | 10,001 lines (10,000 rows) | `timestamp_utc` (`2026-07-03T14:51:57Z`..`2026-11-25T23:52:06Z`), `viewer_created_at` | `timestamp_utc`, `viewer_id`, `viewer_created_at`, `viewer_ip`, `creator_id`, `item_type`, `amount_inr` | Proposed: 1-based physical file line (header = line 1, row 1 = line 2; pending A/C agreement) |
| `moderation_audit.log` | Plain text log (`mixed_kv_and_prose`: 3,000 k=v + 2,000 `[INFO]`/`[WARN]`/`[ERROR]` prose) | 5,000 lines | Leading ISO-UTC (`2026-07-01T05:23:37Z`..`2026-11-25T23:20:51Z`) | k=v keys include `action`, `actor`, `creator_id`, `decision`, `ip`, `override_id`, `policy`, `reason`, `status`, `strike_id`, `target` | 1-based physical line number |
| `payment_gateway.csv` | CSV (1 header + 10,000 rows) | 10,001 lines (10,000 rows) | `timestamp_utc` (`2026-10-01T01:08:32Z`..`2026-11-25T23:07:20Z`) | `timestamp_utc`, `txn_id`, `gateway_ref`, `event_type`, `amount_inr`, `status`, `error_code` (`error_code` empty in 9,957 rows) | Proposed: 1-based physical file line (header = line 1, row 1 = line 2; pending A/C agreement) |
| `rtmp_ingest.log` | Plain text log (`mixed_kv_and_prose`: 6,000 `[INFO]`/`[WARN]`/`[AUDIT]`/`[ERROR]` k=v + 4,000 `ingest-bom-*` syslog) | 10,000 lines | Leading ISO-UTC (`2026-07-01T00:10:44Z`..`2026-11-25T23:38:29Z`) | k=v keys include `active_streams`, `az`, `bitrate_kbps`, `bytes_rx`, `channel_id`, `codec`, `creator_id`, `event`, `incident`, `node`, `reason`, `status` | 1-based physical line number |

---

## 3. Emails (`emails/`) & Slack (`slack/`)

### 3.1 Emails
- **`emails/emails.json`** (JSON array, 200 records, 235,640 bytes)
  - Fields: `email_id` (`EM-0001`..; 200/200 unique), `thread_id` (`THR-0001`..; 40 distinct threads), `sender` (string), `recipients` (list), `cc` (list), `subject`, `body`, `timestamp_utc` (`2026-07-02T09:00:00Z`..`2026-11-25T22:00:00Z`), `attachments` (list; 2 emails reference files: `EM-0018`, `EM-0070`).
  - No `edited` or `deleted` indicator fields present.
- **`emails/attachments/`** (2 readable UTF-8 `.txt` files)
  - `dmca_notice_apex_audio_vortex.txt` (1,703 bytes, 38 lines)
  - `hdfc_fraud_alert_nov17.txt` (2,308 bytes, 37 lines)

### 3.2 Slack
- **`slack/channels.json`** (JSON array, 7 records, 6,610 bytes)
  - Fields: `channel_id` (`CH-01`..; 7/7 unique), `channel_name`, `name`, `created_at` (`2026-07-01T00:00:00Z`), `is_private`, `member_user_ids` (list), `message_count`, `purpose`, `topic`.
- **`slack/users.json`** (JSON array, 60 records, 15,060 bytes)
  - Fields: `user_id` (`U-001`..; 60/60 unique), `emp_id` (`EMP-001`..; 60/60 unique and populated), `name`, `display_name`, `email`, `department`, `role`, `is_admin`.
- **`slack/messages.json`** (JSON array, 650 records, 239,172 bytes)
  - Fields: `message_id` (`SL-0001`..; 650/650 unique), `channel_id` (7 distinct), `channel_name`, `user_id` (59 distinct, all present in `users.json`), `emp_id` (59 distinct, 0 nulls, 0 mismatches against `users.json`), `timestamp_utc` (`2026-07-02T04:30:00Z`..`2026-11-25T19:10:00Z`), `thread_ts` (642 of 650 are valid ISO-8601 UTC; 8 are `null` (`None`) on non-reply messages `SL-0051`, `SL-0115`, `SL-0161`, `SL-0266`, `SL-0301`, `SL-0322`, `SL-0349`, `SL-0379` with `is_thread_reply=False`), `is_thread_reply` (432 `True`), `text`.
  - No `edited`, `deleted`, or `attachments`/`files` fields present.

---

## 4. Documents Inventory (`documents/`)

Total: **30 files** — 20 PDFs (all unencrypted, valid `%PDF-` header, font/text operators detected), 5 DOCX files (all valid ZIP with `word/document.xml`, 0 embedded media), 3 Markdown files (`.md`), and 2 plain text files (`.txt`), all UTF-8 readable.

| File | Format | Pages / Lines | Size (bytes) |
| :--- | :--- | ---: | ---: |
| `Cloud_Configuration_Standard.pdf` | PDF | 3 pp | 179,404 |
| `Community_Guidelines_and_Transparency_Report.pdf` | PDF | 3 pp | 134,489 |
| `Copyright_and_DMCA_Compliance_SOP.pdf` | PDF | 4 pp | 163,867 |
| `Creator_Onboarding_Checklist.docx` | DOCX | — | 41,776 |
| `Data_Breach_Response_Playbook.pdf` | PDF | 3 pp | 163,908 |
| `Data_Retention_and_Audit_Logging_Policy.pdf` | PDF | 3 pp | 176,919 |
| `Diwali_Festive_Promo_Campaign_Brief.pdf` | PDF | 3 pp | 183,783 |
| `Employee_Handbook_2026.pdf` | PDF | 3 pp | 125,296 |
| `Incident_Postmortem_2026_008_CDN.pdf` | PDF | 3 pp | 156,966 |
| `Incident_Postmortem_2026_012_Chat.pdf` | PDF | 3 pp | 157,447 |
| `Information_Security_Onboarding_Guide.pdf` | PDF | 3 pp | 213,079 |
| `Moderation_Team_Shift_Schedule_Nov2026.pdf` | PDF | 4 pp | 265,865 |
| `MWI_Creator_Monetization_Policy_v4.pdf` | PDF | 4 pp | 171,440 |
| `MWI_RTMP_Ingest_Architecture_v2.pdf` | PDF | 3 pp | 176,303 |
| `PR_Crisis_Communication_Template.docx` | DOCX | — | 41,180 |
| `Partner_Contract_Guidelines.docx` | DOCX | — | 42,156 |
| `Payment_Gateway_Integration_Spec.pdf` | PDF | 3 pp | 205,369 |
| `Q1_2026_Town_Hall_Minutes.pdf` | PDF | 3 pp | 162,610 |
| `Q2_2026_Town_Hall_Minutes.pdf` | PDF | 3 pp | 152,296 |
| `Q3_2026_Financial_Summary.pdf` | PDF | 3 pp | 185,365 |
| `Talent_Agency_Partnership_Agreement_Template.docx` | DOCX | — | 41,578 |
| `Trust_and_Safety_Anti_Fraud_Policy.pdf` | PDF | 3 pp | 157,168 |
| `Vendor_SLA_Cloud_Hosting.docx` | DOCX | — | 41,148 |
| `Virtual_Currency_Economy_Design.pdf` | PDF | 3 pp | 199,332 |
| `WebRTC_Low_Latency_SDK_Overview.pdf` | PDF | 3 pp | 139,410 |
| `changelog_transcoder_v4.txt` | TXT | 127 lines | 7,538 |
| `internal_glossary_and_acronyms.md` | MD | 91 lines | 7,927 |
| `release_checklist_q4_2026.md` | MD | 76 lines | 6,178 |
| `sre_oncall_runbook.md` | MD | 107 lines | 6,370 |
| `support_escalation_contacts.txt` | TXT | 139 lines | 10,743 |
