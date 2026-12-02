"""Structured source-locator verification tests across SQL, logs, emails, Slack, and DOC boundaries (Division 5)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.evidence.verify import verify_source_locator, verify_structured_claims
from core.structured.duckdb_store import DuckDBStore, is_duckdb_available

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"
EMAILS_DIR = DATASET_ROOT / "emails"
SLACK_DIR = DATASET_ROOT / "slack"


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestLocatorVerification(unittest.TestCase):
    """Cover every SQL, log, email, Slack, traversal, CSV header, and unsupported locator rule."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "ver_real.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_sql_email_slack_log_and_doc_boundaries_live(self) -> None:
        # 1. Valid SQL locator
        ok_sql = verify_source_locator("[SQL: payouts:PAY-8001]", store=self.store)
        self.assertEqual(ok_sql.verification_status, "verified")
        self.assertTrue(ok_sql.verified)
        self.assertEqual(ok_sql.record["creator_id"], "CR-601")

        # 2. Missing SQL record
        miss_sql = verify_source_locator("[SQL: payouts:PAY-DOES-NOT-EXIST]", store=self.store)
        self.assertEqual(miss_sql.verification_status, "not_found")
        self.assertFalse(miss_sql.verified)

        # 3. Unknown table (including internal _mwi_import_metadata)
        unk_tbl = verify_source_locator("[SQL: nonexistent_tbl:1]", store=self.store)
        self.assertEqual(unk_tbl.verification_status, "not_found")
        meta_tbl = verify_source_locator("[SQL: _mwi_import_metadata:payouts]", store=self.store)
        self.assertEqual(meta_tbl.verification_status, "not_found")

        # 4. Malformed SQL locator
        bad_sql = verify_source_locator("[SQL: bad table; DROP TABLE payouts]", store=self.store)
        self.assertEqual(bad_sql.verification_status, "malformed")

        # 5 & 6. Valid log lines (plain text, JSONL, CSV line 2) and invalid line beyond EOF
        ok_txt = verify_source_locator("[LOG: auth_access.log:3]", logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(ok_txt.verification_status, "verified")
        ok_jsonl = verify_source_locator("[LOG: cloud_acl_audit.json:1]", logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(ok_jsonl.verification_status, "verified")
        ok_csv = verify_source_locator("[LOG: gifting_events.csv:2]", logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(ok_csv.verification_status, "verified")
        self.assertEqual(ok_csv.provenance["data_row_index"], 0)

        bad_line = verify_source_locator("[LOG: auth_access.log:999999]", logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(bad_line.verification_status, "not_found")
        zero_line = verify_source_locator("[LOG: auth_access.log:0]", logs_dir=LOGS_DIR)
        self.assertEqual(zero_line.verification_status, "malformed")

        # 7. CSV header line 1 is NOT verified as an event record
        csv_hdr = verify_source_locator("[LOG: gifting_events.csv:1]", logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(csv_hdr.verification_status, "not_found")
        self.assertFalse(csv_hdr.verified)
        self.assertTrue(csv_hdr.provenance.get("is_csv_header"))

        # 9. Path traversal blocked safely
        for evil in (
            "[LOG: ../README.md:1]",
            "[LOG: ..\\README.md:1]",
            "[LOG: subdir/auth_access.log:1]",
            "[LOG: C:auth_access.log:1]",
        ):
            trav = verify_source_locator(evil, logs_dir=LOGS_DIR)
            self.assertEqual(trav.verification_status, "malformed")
            self.assertEqual(trav.provenance.get("security_code"), "PATH_TRAVERSAL_BLOCKED")

        # 10 & 11. Valid & missing email IDs
        ok_em = verify_source_locator("[EMAIL: EM-0018]", emails_dir=EMAILS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(ok_em.verification_status, "verified")
        self.assertGreaterEqual(len(ok_em.provenance["attachment_refs"]), 1)
        miss_em = verify_source_locator("[EMAIL: EM-999999]", emails_dir=EMAILS_DIR)
        self.assertEqual(miss_em.verification_status, "not_found")

        # 12, 13, 14. Valid Slack, missing Slack, and Slack message with missing thread_ts (SL-0051)
        ok_sl = verify_source_locator("[SLACK: SL-0001]", slack_dir=SLACK_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(ok_sl.verification_status, "verified")
        no_thread_sl = verify_source_locator("[SLACK: SL-0051]", slack_dir=SLACK_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(no_thread_sl.verification_status, "verified")
        self.assertEqual(no_thread_sl.provenance["thread_ts_status"], "missing")
        miss_sl = verify_source_locator("[SLACK: SL-999999]", slack_dir=SLACK_DIR)
        self.assertEqual(miss_sl.verification_status, "not_found")

        # 15. Unsupported Developer A document citation never falsely returns verified
        doc_res = verify_source_locator("[DOC: Trust_and_Safety_Anti_Fraud_Policy.pdf#p2]", store=self.store)
        self.assertEqual(doc_res.verification_status, "unsupported")
        self.assertFalse(doc_res.verified)
        self.assertEqual(doc_res.provenance.get("owner"), "developer-a")

        # 16. Source unavailable handled explicitly
        unavail = verify_source_locator("[EMAIL: EM-0001]", emails_dir=None)
        self.assertEqual(unavail.verification_status, "source_unavailable")

        # Structured claim helper verifies B locators and delegates DOC cleanly
        claim_report = verify_structured_claims(
            [
                {"text": "Approved payout [SQL: payouts:PAY-8001]"},
                {"citation": "[DOC: Employee_Handbook_2026.pdf#p1]"},
            ],
            store=self.store,
        )
        self.assertEqual(claim_report["claim_checks"][0]["locator_verification_status"], "all_locators_verified")
        self.assertEqual(claim_report["claim_checks"][1]["locator_verification_status"], "delegated_to_developer_a")

    def test_synthetic_multiline_csv_and_composite_or_keyless_sql(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 8. Multiline CSV verification (row 0 spans lines 2..3, row 1 is line 4)
            logs_dir = root / "logs"
            logs_dir.mkdir()
            (logs_dir / "multi.csv").write_text(
                'ts,creator_id,note\n2026-10-01T00:00:00Z,CR-1,"line1\nline2"\n2026-10-02T00:00:00Z,CR-2,"ok"\n',
                encoding="utf-8",
            )
            hdr = verify_source_locator("[LOG: multi.csv:1]", logs_dir=logs_dir)
            self.assertEqual(hdr.verification_status, "not_found")
            r0_start = verify_source_locator("[LOG: multi.csv:2]", logs_dir=logs_dir)
            self.assertEqual(r0_start.verification_status, "verified")
            self.assertEqual(r0_start.provenance["physical_line_start"], 2)
            self.assertEqual(r0_start.provenance["physical_line_end"], 3)
            self.assertEqual(r0_start.provenance["data_row_index"], 0)
            r0_cont = verify_source_locator("[LOG: multi.csv:3]", logs_dir=logs_dir)
            self.assertEqual(r0_cont.verification_status, "verified")
            self.assertEqual(r0_cont.canonical_locator, "[LOG: multi.csv:2]")
            r1 = verify_source_locator("[LOG: multi.csv:4]", logs_dir=logs_dir)
            self.assertEqual(r1.verification_status, "verified")
            self.assertEqual(r1.provenance["data_row_index"], 1)

            # Composite & keyless SQLite tables handled explicitly
            sdb = root / "comp.db"
            conn = sqlite3.connect(sdb)
            conn.executescript(
                """
                CREATE TABLE comp_tbl (k1 TEXT NOT NULL, k2 TEXT NOT NULL, val TEXT, PRIMARY KEY (k1, k2));
                INSERT INTO comp_tbl VALUES ('A', 'B', 'ok');
                CREATE TABLE keyless_tbl (x TEXT);
                INSERT INTO keyless_tbl VALUES ('row1');
                """
            )
            conn.commit()
            conn.close()
            duck = DuckDBStore(root / "comp.duckdb")
            duck.import_sqlite_database(sdb, project_root=root)

            bad_comp = verify_source_locator("[SQL: comp_tbl:A]", store=duck)
            self.assertEqual(bad_comp.verification_status, "unsupported")
            ok_comp = verify_source_locator("[SQL: comp_tbl:A|B]", store=duck)
            self.assertEqual(ok_comp.verification_status, "verified")
            self.assertEqual(ok_comp.record["val"], "ok")
            nokey = verify_source_locator("[SQL: keyless_tbl:row1]", store=duck)
            self.assertEqual(nokey.verification_status, "unsupported")

            # Wrong composite-key arity or empty component -> unsupported (not crash / not found)
            bad_comp = verify_source_locator("[SQL: comp_tbl:A]", store=duck)
            self.assertEqual(bad_comp.verification_status, "unsupported")
            empty_comp = verify_source_locator("[SQL: comp_tbl:A|]", store=duck)
            self.assertEqual(empty_comp.verification_status, "unsupported")

            # Missing SQL row & missing table & unrecognized locator syntax
            missing_row = verify_source_locator("[SQL: comp_tbl:ZZ|99]", store=duck)
            self.assertEqual(missing_row.verification_status, "not_found")
            missing_tbl = verify_source_locator("[SQL: no_such_tbl:1]", store=duck)
            self.assertEqual(missing_tbl.verification_status, "not_found")
            bad_syntax = verify_source_locator("not a bracketed locator", store=duck)
            self.assertEqual(bad_syntax.verification_status, "malformed")

            # LOG CRLF handling, negative line rejection, and missing log file
            log_dir = root / "logs_edge"
            log_dir.mkdir()
            (log_dir / "crlf.log").write_bytes(b"2026-10-01T00:00:00Z [INFO] first\r\n2026-10-01T00:00:01Z [INFO] second\r\n")
            ok_log = verify_source_locator("[LOG: crlf.log:2]", logs_dir=log_dir)
            self.assertEqual(ok_log.verification_status, "verified")
            self.assertIn("second", ok_log.record["raw_text"])

            oob_log = verify_source_locator("[LOG: crlf.log:99]", logs_dir=log_dir)
            self.assertEqual(oob_log.verification_status, "not_found")
            miss_log = verify_source_locator("[LOG: does_not_exist.log:1]", logs_dir=log_dir)
            self.assertEqual(miss_log.verification_status, "not_found")
            bad_log = verify_source_locator("[LOG: crlf.log:0]", logs_dir=log_dir)
            self.assertEqual(bad_log.verification_status, "malformed")

            # verify_structured_claims status matrix: all_verified, partially_verified, locators_unverified, no_structured_locators
            claims_res = verify_structured_claims(
                [
                    {"citations": ["[SQL: comp_tbl:A|B]", "[LOG: crlf.log:2]"]},
                    {"citations": ["[SQL: comp_tbl:A|B]", "[LOG: crlf.log:99]"]},
                    {"text": "Claim citing missing [LOG: crlf.log:99]"},
                    {"text": "Plain prose without structured locators"},
                ],
                store=duck,
                logs_dir=log_dir,
            )
            self.assertEqual(claims_res["total_claims"], 4)
            statuses = [c["locator_verification_status"] for c in claims_res["claim_checks"]]
            self.assertEqual(
                statuses,
                ["all_locators_verified", "partially_verified", "locators_unverified", "no_structured_locators"],
            )
