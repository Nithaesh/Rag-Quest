"""Cross-source chronological UTC timeline tests (Division 4)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.entities.timeline import build_entity_timeline
from core.structured.duckdb_store import DuckDBStore, is_duckdb_available
from core.structured.tools import build_timeline

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"
EMAILS_DIR = DATASET_ROOT / "emails"
SLACK_DIR = DATASET_ROOT / "slack"


def _create_timeline_synthetic_fixture(root: Path) -> tuple[DuckDBStore, Path, Path, Path]:
    sqlite_path = root / "tl_syn.db"
    conn = sqlite3.connect(sqlite_path)
    try:
        conn.executescript(
            """
            CREATE TABLE employees (
                emp_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, department TEXT NOT NULL,
                email TEXT NOT NULL, manager_id TEXT, workstation_ip TEXT NOT NULL
            );
            CREATE TABLE creators (
                creator_id TEXT PRIMARY KEY, handle TEXT NOT NULL, tier TEXT NOT NULL,
                watch_hours_q3 INTEGER NOT NULL, kyc_status TEXT NOT NULL, agency_id TEXT, ad_split_pct INTEGER NOT NULL
            );
            CREATE TABLE payouts (
                payout_id TEXT PRIMARY KEY, creator_id TEXT NOT NULL, gross_inr REAL NOT NULL,
                platform_fee_inr REAL NOT NULL, net_inr REAL NOT NULL, status TEXT NOT NULL,
                approved_by TEXT, paid_at TEXT
            );
            INSERT INTO employees VALUES
                ('EMP-50', 'Neha Kapoor', 'Analyst', 'Trust', 'neha.kapoor@mwi.in', NULL, '10.88.0.50'),
                ('EMP-51', 'Quiet Emp', 'Analyst', 'Trust', 'quiet@mwi.in', NULL, '10.88.0.51');
            INSERT INTO creators VALUES ('CR-50', 'NovaStream', 'Partner', 3000, 'VERIFIED', NULL, 70);
            INSERT INTO payouts VALUES
                ('PAY-501', 'CR-50', 5000.0, 500.0, 4500.0, 'PAID', 'EMP-50', '2026-10-10T10:00:00Z'),
                ('PAY-502', 'CR-50', 6000.0, 600.0, 5400.0, 'FROZEN', NULL, NULL),
                ('PAY-503', 'CR-50', 7000.0, 700.0, 6300.0, 'PAID', 'EMP-50', '2026-10-10T15:30:00+05:30'),
                ('PAY-504', 'CR-50', 8000.0, 800.0, 7200.0, 'PAID', 'EMP-50', '2026-10-10T11:00:00'),
                ('PAY-505', 'CR-50', 9000.0, 900.0, 8100.0, 'PAID', 'EMP-50', 'not-a-timestamp');
            """
        )
        conn.commit()
    finally:
        conn.close()

    duck = DuckDBStore(root / "tl_syn.duckdb")
    duck.import_sqlite_database(sqlite_path, project_root=root)

    slack_dir = root / "slack"
    slack_dir.mkdir(parents=True, exist_ok=True)
    (slack_dir / "channels.json").write_text(
        json.dumps([{"channel_id": "CH-1", "channel_name": "trust", "name": "trust", "created_at": "2026-07-01T00:00:00Z"}]),
        encoding="utf-8",
    )
    (slack_dir / "users.json").write_text(
        json.dumps([{"user_id": "U-50", "emp_id": "EMP-50", "name": "Neha Kapoor", "display_name": "neha", "email": "neha.kapoor@mwi.in"}]),
        encoding="utf-8",
    )
    (slack_dir / "messages.json").write_text(
        json.dumps(
            [
                {
                    "message_id": "SL-5001",
                    "channel_id": "CH-1",
                    "channel_name": "trust",
                    "user_id": "U-50",
                    "emp_id": "EMP-50",
                    "timestamp_utc": "2026-10-10T10:00:00Z",
                    "thread_ts": None,
                    "is_thread_reply": False,
                    "text": "Investigating CR-50 payout pause",
                },
                {
                    "message_id": "SL-5002",
                    "channel_id": "CH-1",
                    "channel_name": "trust",
                    "user_id": "U-50",
                    "emp_id": "EMP-50",
                    "timestamp_utc": "2026-10-10T10:05:00Z",
                    "thread_ts": "2026-10-10T10:00:00Z",
                    "is_thread_reply": True,
                    "text": "Follow-up reply on CR-50 thread",
                },
            ]
        ),
        encoding="utf-8",
    )

    emails_dir = root / "emails"
    emails_dir.mkdir(parents=True, exist_ok=True)
    # Deliberately include duplicate identical email record to check duplicate event handling
    email_obj = {
        "email_id": "EM-5001",
        "thread_id": "THR-500",
        "sender": "neha.kapoor@mwi.in",
        "recipients": ["audit@mwi.in"],
        "cc": [],
        "subject": "CR-50 review",
        "body": "Reviewing CR-50 and EMP-50 override.",
        "timestamp_utc": "2026-10-10T10:00:00Z",
        "attachments": [],
    }
    (emails_dir / "emails.json").write_text(json.dumps([email_obj, email_obj]), encoding="utf-8")

    logs_dir = root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    # 13 & 14. Multiline CSV record preserving physical line numbers (header=1, row0=line2..3, row1=line4)
    (logs_dir / "gifting_events.csv").write_text(
        "timestamp_utc,creator_id,note,amount_inr\n"
        '2026-10-10T09:50:00Z,CR-50,"first line\nsecond line",500\n'
        '2026-10-10T10:00:00Z,CR-50,"single line",750\n',
        encoding="utf-8",
    )
    # 15 & conflicted timestamps in JSONL
    (logs_dir / "cloud_acl_audit.json").write_text(
        json.dumps({"timestamp_utc": "2026-10-10T12:00:00Z", "actor_ip": "10.88.0.50", "action": "READ", "resource": "s3://audit"}) + "\n"
        + json.dumps({"timestamp_utc": "2026-10-10T13:00:00Z", "created_at": "2026-10-10T14:00:00Z", "actor_ip": "10.88.0.50", "action": "CONFLICT"}) + "\n",
        encoding="utf-8",
    )
    return duck, logs_dir, emails_dir, slack_dir


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestTimelineSyntheticEdgeCases(unittest.TestCase):
    """Cover timestamps, tie-breaking, CSV multiline locators, conflicts, and date filtering."""

    def test_timestamps_tie_breaking_filtering_and_locators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            duck, logs_dir, emails_dir, slack_dir = _create_timeline_synthetic_fixture(Path(tmp))

            res = build_entity_timeline(
                ["CR-50", "EMP-50"],
                store=duck,
                logs_dir=logs_dir,
                emails_dir=emails_dir,
                slack_dir=slack_dir,
            )

            # 1, 2, 3, 4, 5, 17, 18. Valid UTC + offset (+05:30 -> 10:00Z) separated from missing/naive/invalid/conflicting
            by_loc_valid = {ev.source_locator: ev for ev in res.events}
            by_loc_unparsed = {ev.source_locator: ev for ev in res.unparsed_or_ambiguous_events}

            self.assertIn("[SQL: payouts:PAY-501]", by_loc_valid)
            self.assertEqual(by_loc_valid["[SQL: payouts:PAY-501]"].timestamp_status, "valid_utc")

            # PAY-503: 2026-10-10T15:30:00+05:30 converts strictly to 2026-10-10T10:00:00Z
            self.assertIn("[SQL: payouts:PAY-503]", by_loc_valid)
            self.assertEqual(by_loc_valid["[SQL: payouts:PAY-503]"].timestamp_status, "normalized_to_utc")
            self.assertEqual(by_loc_valid["[SQL: payouts:PAY-503]"].timestamp_utc, "2026-10-10T10:00:00Z")
            self.assertEqual(by_loc_valid["[SQL: payouts:PAY-503]"].timestamp_raw, "2026-10-10T15:30:00+05:30")

            # PAY-502 missing, PAY-504 naive, PAY-505 invalid, JSONL line 2 conflicting -> ALL retained separately
            self.assertEqual(by_loc_unparsed["[SQL: payouts:PAY-502]"].timestamp_status, "missing")
            self.assertEqual(by_loc_unparsed["[SQL: payouts:PAY-504]"].timestamp_status, "ambiguous_no_tz")
            self.assertEqual(by_loc_unparsed["[SQL: payouts:PAY-505]"].timestamp_status, "invalid")
            self.assertEqual(by_loc_unparsed["[LOG: cloud_acl_audit.json:2]"].timestamp_status, "ambiguous_conflicting_timestamps")
            self.assertTrue(by_loc_unparsed["[LOG: cloud_acl_audit.json:2]"].provenance["timestamp_conflict"])

            # 6 & 7. Multiple events at 2026-10-10T10:00:00Z follow deterministic tie-breaker [email, slack, sql, log]
            tied_10am = [ev for ev in res.events if ev.timestamp_utc == "2026-10-10T10:00:00Z"]
            self.assertEqual(
                [ev.source_type for ev in tied_10am],
                ["email", "slack", "sql", "sql", "log"],
            )
            self.assertEqual(
                [ev.source_locator for ev in tied_10am],
                [
                    "[EMAIL: EM-5001]",
                    "[SLACK: SL-5001]",
                    "[SQL: payouts:PAY-501]",
                    "[SQL: payouts:PAY-503]",
                    "[LOG: gifting_events.csv:4]",
                ],
            )

            # 9 & 10. Slack message with thread_ts=None AND reply both preserved cleanly
            self.assertEqual(by_loc_valid["[SLACK: SL-5001]"].attributes["thread_ts_status"], "missing")
            self.assertFalse(by_loc_valid["[SLACK: SL-5001]"].attributes["is_thread_reply"])
            self.assertTrue(by_loc_valid["[SLACK: SL-5002]"].attributes["is_thread_reply"])

            # 13, 14, 15. Multiline CSV shifts subsequent row to physical line 4, data_row_index=1; JSONL line 1 is candidate IP
            csv_row0 = by_loc_valid["[LOG: gifting_events.csv:2]"]
            csv_row1 = by_loc_valid["[LOG: gifting_events.csv:4]"]
            self.assertEqual(csv_row0.attributes["physical_line_start"], 2)
            self.assertEqual(csv_row0.attributes["physical_line_end"], 3)
            self.assertEqual(csv_row0.attributes["data_row_index"], 0)
            self.assertEqual(csv_row1.attributes["data_row_index"], 1)
            self.assertEqual(by_loc_valid["[LOG: cloud_acl_audit.json:1]"].match_status, "candidate")

            # 22, 23, 24. Shared events list both matched entities and deduplicated identical duplicate email
            self.assertEqual(set(by_loc_valid["[SQL: payouts:PAY-501]"].matched_entity_ids), {"CR-50", "EMP-50"})
            self.assertGreaterEqual(res.deduplicated_duplicates_merged, 1)

            # 20 & 21. Inclusive start/end UTC filtering + invalid bound error
            bounded = build_entity_timeline(
                ["CR-50", "EMP-50"],
                start="2026-10-10T10:00:00Z",
                end="2026-10-10T10:00:00Z",
                store=duck,
                logs_dir=logs_dir,
                emails_dir=emails_dir,
                slack_dir=slack_dir,
            )
            self.assertEqual(len(bounded.events), 5)
            self.assertTrue(all(ev.timestamp_utc == "2026-10-10T10:00:00Z" for ev in bounded.events))
            # Unparsed events still retained transparently even when start/end bounds are set
            self.assertEqual(len(bounded.unparsed_or_ambiguous_events), 4)

            bad_tool = build_timeline(["CR-50"], start="2026-10-10 10:00:00", store=duck)
            self.assertFalse(bad_tool["success"])
            self.assertEqual(bad_tool["error"]["code"], "INVALID_TIME_FILTER")

            inverted_tool = build_timeline(
                ["CR-50"], start="2026-10-11T00:00:00Z", end="2026-10-10T00:00:00Z", store=duck
            )
            self.assertFalse(inverted_tool["success"])
            self.assertEqual(inverted_tool["error"]["code"], "INVALID_TIME_FILTER")

            strict_after = build_entity_timeline(
                ["CR-50", "EMP-50"],
                start="2026-10-10T10:00:01Z",
                end="2026-10-10T10:04:59Z",
                store=duck,
                logs_dir=logs_dir,
                emails_dir=emails_dir,
                slack_dir=slack_dir,
            )
            self.assertEqual(strict_after.events, [])

            # 16 & 19. Missing source dir tolerance + quiet/missing entities return clean empty timelines
            missing_src = build_entity_timeline(
                ["CR-50"], store=duck, logs_dir=Path(tmp) / "no_logs", emails_dir=Path(tmp) / "no_emails"
            )
            self.assertEqual([ev.source_locator for ev in missing_src.events], ["[SQL: payouts:PAY-501]", "[SQL: payouts:PAY-503]"])
            quiet = build_entity_timeline(["EMP-51"], store=duck, logs_dir=logs_dir, emails_dir=emails_dir, slack_dir=slack_dir)
            self.assertEqual(quiet.events, [])
            missing_ent = build_entity_timeline(["EMP-9999"], store=duck, logs_dir=logs_dir, emails_dir=emails_dir, slack_dir=slack_dir)
            self.assertEqual(missing_ent.events, [])
            self.assertEqual(missing_ent.resolution_notes[0]["resolution_status"], "unresolved")

            # 25. Repeatability
            res2 = build_entity_timeline(["CR-50", "EMP-50"], store=duck, logs_dir=logs_dir, emails_dir=emails_dir, slack_dir=slack_dir)
            self.assertEqual(res.to_dict(), res2.to_dict())


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestTimelineRealDataset(unittest.TestCase):
    """Verify multi-source timelines against the live unmodified MWI dataset."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "tl_real.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_real_cross_source_timeline_and_slack_missing_thread_ts(self) -> None:
        # EMP-001 appears across Slack (including emails/log/SQL) and payouts/incidents/permissions
        out = build_timeline(
            ["EMP-001", "CR-601"],
            store=self.store,
            logs_dir=LOGS_DIR,
            emails_dir=EMAILS_DIR,
            slack_dir=SLACK_DIR,
            dataset_root=DATASET_ROOT,
            limit=300,
        )
        self.assertTrue(out["success"], msg=str(out.get("error")))
        data = out["data"]
        events = data["events"]
        self.assertGreater(len(events), 10)

        # Verify strict non-decreasing timestamp ordering
        timestamps = [ev["timestamp_utc"] for ev in events]
        self.assertEqual(timestamps, sorted(timestamps))

        # Verify multiple source families appear with real citations
        source_types = {ev["source_type"] for ev in events}
        self.assertTrue({"sql", "log", "email", "slack"}.issubset(source_types))

        # Verify SL-0051 (one of the 8 known missing thread_ts Slack messages) is preserved cleanly when its author is queried
        msgs = json.loads((SLACK_DIR / "messages.json").read_text(encoding="utf-8"))
        sl0051 = next(m for m in msgs if m["message_id"] == "SL-0051")
        author_emp = sl0051["emp_id"]
        sl_tl = build_entity_timeline([author_emp], store=self.store, slack_dir=SLACK_DIR)
        sl_evs = {ev.source_locator: ev for ev in sl_tl.events}
        self.assertIn("[SLACK: SL-0051]", sl_evs)
        self.assertEqual(sl_evs["[SLACK: SL-0051]"].timestamp_status, "valid_utc")
        self.assertEqual(sl_evs["[SLACK: SL-0051]"].attributes["thread_ts_status"], "missing")
        self.assertFalse(sl_evs["[SLACK: SL-0051]"].attributes["is_thread_reply"])

        # Verify real FROZEN/PENDING payouts with paid_at=None are retained in unparsed_or_ambiguous_events
        unparsed_payouts = [
            ev for ev in data["unparsed_or_ambiguous_events"] if ev["source_type"] == "sql" and ev["source_locator"].startswith("[SQL: payouts:")
        ]
        self.assertGreaterEqual(len(unparsed_payouts), 1)
        self.assertEqual(unparsed_payouts[0]["timestamp_status"], "missing")

    def test_exhaustive_div4_pagination_beyond_200_alias_dedup_and_bounds(self) -> None:
        # Multi-entity live query exceeding BOTH default limit=200 AND max limit=500
        page1 = build_entity_timeline(
            ["EMP-001", "emp-001", "U-001", "CR-601", "CR-101", "EMP-020"],
            store=self.store,
            logs_dir=LOGS_DIR,
            emails_dir=EMAILS_DIR,
            slack_dir=SLACK_DIR,
            limit=200,
            offset=0,
        )
        # Canonical alias consolidation: resolved_target_ids & entity_profiles must NOT contain duplicates
        self.assertEqual(page1.resolved_target_ids, ["EMP-001", "CR-601", "CR-101", "EMP-020"])
        self.assertEqual(
            [p["entity_id"] for p in page1.entity_profiles],
            ["EMP-001", "CR-601", "CR-101", "EMP-020"],
        )

        total = page1.total_matched_chronological
        self.assertGreater(total, 500)
        self.assertTrue(page1.truncated)
        self.assertEqual(page1.returned_count, 200)

        # Page through all records in chunks of 200 and verify zero skips, zero overlaps, full order preservation
        collected = list(page1.events)
        next_off = 200
        while next_off < total:
            pg = build_entity_timeline(
                ["EMP-001", "CR-601", "CR-101", "EMP-020"],
                store=self.store,
                logs_dir=LOGS_DIR,
                emails_dir=EMAILS_DIR,
                slack_dir=SLACK_DIR,
                limit=200,
                offset=next_off,
            )
            collected.extend(pg.events)
            self.assertEqual(pg.truncated, (next_off + len(pg.events)) < total)
            next_off += 200

        self.assertEqual(len(collected), total)
        self.assertEqual(
            len({(ev.source_locator, ev.event_type, ev.timestamp_raw) for ev in collected}),
            total,
        )
        all_ts = [ev.timestamp_utc for ev in collected]
        self.assertEqual(all_ts, sorted(all_ts))

        # Clamp limit=9999 -> 500, and offset beyond end -> empty page
        capped = build_entity_timeline(
            ["EMP-001", "CR-601", "CR-101", "EMP-020"],
            store=self.store,
            logs_dir=LOGS_DIR,
            emails_dir=EMAILS_DIR,
            slack_dir=SLACK_DIR,
            limit=9999,
            offset=0,
        )
        self.assertEqual(capped.limit, 500)
        self.assertEqual(capped.returned_count, 500)
        self.assertTrue(capped.truncated)

        beyond = build_entity_timeline(
            ["EMP-001", "CR-601", "CR-101", "EMP-020"],
            store=self.store,
            logs_dir=LOGS_DIR,
            emails_dir=EMAILS_DIR,
            slack_dir=SLACK_DIR,
            limit=200,
            offset=total + 50,
        )
        self.assertEqual(beyond.events, [])
        self.assertEqual(beyond.returned_count, 0)
        self.assertFalse(beyond.truncated)

        # Empty entity_ids request handled cleanly
        empty_tl = build_entity_timeline(["", "   "], store=self.store)
        self.assertEqual(empty_tl.events, [])
        self.assertEqual(empty_tl.total_matched_chronological, 0)
