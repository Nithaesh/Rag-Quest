"""Deterministic entity resolution unit & real-dataset integration tests (Division 4)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.entities.resolve import resolve_entity_records
from core.structured.duckdb_store import DuckDBStore, is_duckdb_available
from core.structured.tools import resolve_entity

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"
EMAILS_DIR = DATASET_ROOT / "emails"
SLACK_DIR = DATASET_ROOT / "slack"


def _build_synthetic_fixture(root: Path) -> tuple[DuckDBStore, Path, Path, Path]:
    """Create a controlled SQLite->DuckDB, Slack, Email, Log fixture covering edge cases."""
    sqlite_path = root / "synthetic.db"
    conn = sqlite3.connect(sqlite_path)
    try:
        conn.executescript(
            """
            CREATE TABLE agencies (
                agency_id TEXT PRIMARY KEY, name TEXT NOT NULL, contact_email TEXT NOT NULL,
                commission_pct REAL NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE creators (
                creator_id TEXT PRIMARY KEY, handle TEXT NOT NULL, tier TEXT NOT NULL,
                watch_hours_q3 INTEGER NOT NULL, kyc_status TEXT NOT NULL, agency_id TEXT, ad_split_pct INTEGER NOT NULL
            );
            CREATE TABLE employees (
                emp_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, department TEXT NOT NULL,
                email TEXT NOT NULL, manager_id TEXT, workstation_ip TEXT NOT NULL
            );
            CREATE TABLE channel_status (
                creator_id TEXT PRIMARY KEY, is_live INTEGER NOT NULL, strike_count INTEGER NOT NULL,
                discovery_throttle_flag INTEGER NOT NULL, updated_by TEXT, updated_at TEXT NOT NULL
            );
            CREATE TABLE payouts (
                payout_id TEXT PRIMARY KEY, creator_id TEXT NOT NULL, gross_inr REAL NOT NULL,
                platform_fee_inr REAL NOT NULL, net_inr REAL NOT NULL, status TEXT NOT NULL,
                approved_by TEXT, paid_at TEXT
            );
            CREATE TABLE transactions (
                txn_id TEXT PRIMARY KEY, viewer_id TEXT NOT NULL, creator_id TEXT NOT NULL,
                item_type TEXT NOT NULL, amount_inr REAL NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            INSERT INTO agencies VALUES ('AG-01', 'Apex Talent', 'contact@apextalent.in', 15.0, '2026-07-01T00:00:00Z');
            INSERT INTO creators VALUES
                ('CR-10', 'SharedHandle', 'Partner', 1000, 'VERIFIED', 'AG-01', 70),
                ('CR-11', 'sharedhandle', 'Affiliate', 500, 'PENDING', NULL, 60),
                ('CR-12', 'UniqueBlade', 'Partner', 2000, 'VERIFIED', 'AG-01', 70);
            INSERT INTO employees VALUES
                ('EMP-10', 'Asha Nair', 'Analyst', 'Finance', 'shared@mwi.in', NULL, '10.99.1.10'),
                ('EMP-11', 'Rohan Mehta', 'Analyst', 'Trust', 'shared@mwi.in', 'EMP-10', '10.99.1.11'),
                ('EMP-12', 'Kiran Verma', 'Manager', 'Ops', 'kiran.verma@mwi.in', NULL, '10.99.1.12'),
                ('EMP-13', 'Kiran Verma', 'Specialist', 'Safety', 'kiran.verma2@mwi.in', 'EMP-12', '10.99.1.13'),
                ('EMP-14', 'Conflict User', 'Engineer', 'Infra', 'real.conflict@mwi.in', NULL, '10.99.1.14');
            INSERT INTO channel_status VALUES ('CR-12', 1, 0, 0, 'EMP-12', '2026-10-01T12:00:00Z');
            INSERT INTO payouts VALUES ('PAY-9001', 'CR-12', 10000.0, 1000.0, 9000.0, 'PAID', 'EMP-12', '2026-10-10T10:00:00Z');
            INSERT INTO transactions VALUES ('TXN-9001', 'VWR-700', 'CR-12', 'SuperChat', 500.0, 'SUCCESS', '2026-10-09T09:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    duck = DuckDBStore(root / "synthetic.duckdb")
    duck.import_sqlite_database(sqlite_path, project_root=root)

    slack_dir = root / "slack"
    slack_dir.mkdir(parents=True, exist_ok=True)
    (slack_dir / "channels.json").write_text(
        json.dumps([{"channel_id": "CH-01", "channel_name": "ops", "name": "ops", "created_at": "2026-07-01T00:00:00Z"}]),
        encoding="utf-8",
    )
    (slack_dir / "users.json").write_text(
        json.dumps(
            [
                {
                    "user_id": "U-12",
                    "emp_id": "EMP-12",
                    "name": "Kiran Verma",
                    "display_name": "kverma",
                    "email": "kiran.verma@mwi.in",
                },
                {
                    "user_id": "U-14",
                    "emp_id": "EMP-14",
                    "name": "Conflict User",
                    "display_name": "cuser",
                    "email": "wrong.slack@mwi.in",
                },
            ]
        ),
        encoding="utf-8",
    )
    (slack_dir / "messages.json").write_text("[]", encoding="utf-8")

    emails_dir = root / "emails"
    emails_dir.mkdir(parents=True, exist_ok=True)
    (emails_dir / "emails.json").write_text("[]", encoding="utf-8")

    logs_dir = root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "auth_access.log").write_text(
        "2026-10-10T08:00:00Z [AUTH] emp_id=EMP-12 ip=10.99.1.12 status=SUCCESS\n",
        encoding="utf-8",
    )
    return duck, logs_dir, emails_dir, slack_dir


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestEntityResolutionRealDataset(unittest.TestCase):
    """Verify exact resolution, normalization, candidates, and record separation on live MWI data."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "ent_real.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_canonical_ids_and_normalization_live(self) -> None:
        # 1. Exact employee ID + 6/7. case & whitespace normalization + 20. preserve original IDs
        emp = resolve_entity_records(
            "  emp-001  ",
            store=self.store,
            logs_dir=LOGS_DIR,
            emails_dir=EMAILS_DIR,
            slack_dir=SLACK_DIR,
            include_log_candidates=False,
        )
        self.assertEqual(emp.resolution_status, "resolved")
        self.assertEqual(emp.original_query, "  emp-001  ")
        self.assertEqual(emp.original_source_id, "EMP-001")
        self.assertEqual(emp.resolved_entity_id, "EMP-001")
        self.assertEqual(emp.entity_type, "employee")
        self.assertIn("[SQL: employees:EMP-001]", emp.source_references)
        self.assertEqual(emp.linked_identifiers.get("slack_user_id"), "U-001")

        # 2. Exact creator ID
        cr = resolve_entity_records("CR-101", store=self.store, include_log_candidates=False)
        self.assertEqual(cr.resolution_status, "resolved")
        self.assertEqual(cr.resolved_entity_id, "CR-101")
        self.assertEqual(cr.entity_type, "creator")
        self.assertEqual(cr.canonical_attributes["handle"], "OrionBlade")

        # 3. Exact agency ID
        ag = resolve_entity_records("AG-01", store=self.store, include_log_candidates=False)
        self.assertEqual(ag.resolution_status, "resolved")
        self.assertEqual(ag.resolved_entity_id, "AG-01")
        self.assertEqual(ag.entity_type, "agency")

        # 4. Verified Slack-user mapping (U-001 -> EMP-001)
        su = resolve_entity_records(
            "U-001",
            store=self.store,
            slack_dir=SLACK_DIR,
            include_log_candidates=False,
        )
        self.assertEqual(su.resolution_status, "resolved")
        self.assertEqual(su.resolved_entity_id, "EMP-001")
        self.assertEqual(su.entity_type, "employee")
        self.assertEqual(su.original_source_id, "U-001")

        # 5. Unique email mapping (case + whitespace normalized)
        by_email = resolve_entity_records(
            "  NANDINI.PUROHIT@MWI.IN ",
            store=self.store,
            slack_dir=SLACK_DIR,
            include_log_candidates=False,
        )
        self.assertEqual(by_email.resolution_status, "resolved")
        self.assertEqual(by_email.resolved_entity_id, "EMP-020")
        self.assertEqual(by_email.entity_type, "employee")

        # Unique creator handle lookup
        by_handle = resolve_entity_records("  orionblade ", store=self.store, include_log_candidates=False)
        self.assertEqual(by_handle.resolution_status, "resolved")
        self.assertEqual(by_handle.resolved_entity_id, "CR-101")

    def test_record_vs_entity_and_weak_candidates_live(self) -> None:
        # 16 & 17. Payout record separates creator recipient from employee approver
        pay = resolve_entity_records("PAY-8001", store=self.store, include_log_candidates=False)
        self.assertEqual(pay.resolution_status, "resolved")
        self.assertTrue(pay.is_record_identifier)
        self.assertEqual(pay.entity_type, "payout_record")
        rel_map = {r["relationship_type"]: r for r in pay.related_entities}
        self.assertEqual(rel_map["payout_recipient_creator"]["entity_id"], "CR-601")
        self.assertEqual(rel_map["payout_approver_employee"]["entity_id"], "EMP-040")
        self.assertNotEqual(
            rel_map["payout_recipient_creator"]["entity_id"],
            rel_map["payout_approver_employee"]["entity_id"],
        )

        # 18. Transaction ID stays transaction_record, distinct from creator & viewer
        txn = resolve_entity_records("TXN-00001", store=self.store, include_log_candidates=False)
        self.assertEqual(txn.resolution_status, "resolved")
        self.assertTrue(txn.is_record_identifier)
        self.assertEqual(txn.entity_type, "transaction_record")
        txn_rels = {r["relationship_type"] for r in txn.related_entities}
        self.assertIn("received_by_creator", txn_rels)
        self.assertIn("initiated_by_viewer", txn_rels)

        # 14. Weak name candidate never auto-merged
        weak_name = resolve_entity_records("Kapoor", store=self.store, include_log_candidates=False)
        self.assertIn(weak_name.resolution_status, {"candidate", "ambiguous"})
        self.assertIsNone(weak_name.resolved_entity_id)
        self.assertGreaterEqual(len(weak_name.candidate_matches), 1)

        # 15. IP-based candidate never auto-merged
        ip_res = resolve_entity_records(
            "10.42.10.36",
            store=self.store,
            logs_dir=LOGS_DIR,
            include_log_candidates=True,
        )
        self.assertEqual(ip_res.resolution_status, "candidate")
        self.assertIsNone(ip_res.resolved_entity_id)
        self.assertTrue(any(c["entity_id"] == "EMP-020" for c in ip_res.candidate_matches))

        # 12 & 13. Missing and unknown identifiers
        empty_resp = resolve_entity("   ", store=self.store)
        self.assertFalse(empty_resp["success"])
        self.assertEqual(empty_resp["error"]["code"], "INVALID_ENTITY_QUERY")

        none_res = resolve_entity_records(None, store=self.store, include_log_candidates=False)
        self.assertEqual(none_res.resolution_status, "unresolved")
        self.assertEqual(none_res.classification, "invalid_input")

        unknown = resolve_entity_records("EMP-99999", store=self.store, include_log_candidates=False)
        self.assertEqual(unknown.resolution_status, "unresolved")
        self.assertIsNone(unknown.resolved_entity_id)

        # 19. Deterministic repeatability
        r1 = resolve_entity_records("EMP-020", store=self.store, slack_dir=SLACK_DIR, include_log_candidates=False)
        r2 = resolve_entity_records("EMP-020", store=self.store, slack_dir=SLACK_DIR, include_log_candidates=False)
        self.assertEqual(r1.to_dict(), r2.to_dict())


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestEntityResolutionAmbiguityAndConflicts(unittest.TestCase):
    """Synthetic fixture tests guaranteeing ambiguous or conflicting data never auto-merges."""

    def test_duplicate_email_handle_display_name_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            duck, logs_dir, emails_dir, slack_dir = _build_synthetic_fixture(Path(tmp))

            # 8. Duplicate email -> ambiguous, resolved_entity_id is None
            dup_em = resolve_entity_records("shared@mwi.in", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(dup_em.resolution_status, "ambiguous")
            self.assertIsNone(dup_em.resolved_entity_id)
            self.assertEqual({c["entity_id"] for c in dup_em.candidate_matches}, {"EMP-10", "EMP-11"})

            # 9. Duplicate creator handle -> ambiguous
            dup_hd = resolve_entity_records("SharedHandle", store=duck, include_log_candidates=False)
            self.assertEqual(dup_hd.resolution_status, "ambiguous")
            self.assertIsNone(dup_hd.resolved_entity_id)
            self.assertEqual({c["entity_id"] for c in dup_hd.candidate_matches}, {"CR-10", "CR-11"})

            # 10. Duplicate display name -> ambiguous, no merge
            dup_nm = resolve_entity_records("Kiran Verma", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(dup_nm.resolution_status, "ambiguous")
            self.assertIsNone(dup_nm.resolved_entity_id)
            emp_cands = {c["entity_id"] for c in dup_nm.candidate_matches if c["entity_type"] == "employee"}
            self.assertEqual(emp_cands, {"EMP-12", "EMP-13"})

            # 11. Conflicting Slack vs SQLite email for U-14 / EMP-14 -> conflict
            conflict = resolve_entity_records("U-14", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(conflict.resolution_status, "conflict")
            self.assertIsNone(conflict.resolved_entity_id)
            self.assertGreaterEqual(len(conflict.candidate_matches), 2)

            # Wrapped ToolResponse check preserves structured data
            tool_out = resolve_entity("U-12", store=duck, slack_dir=slack_dir, logs_dir=logs_dir, emails_dir=emails_dir)
            self.assertTrue(tool_out["success"])
            self.assertEqual(tool_out["data"]["resolved_entity_id"], "EMP-12")

    def test_exhaustive_div4_false_merge_false_non_merge_weak_signals_and_record_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            duck, logs_dir, emails_dir, slack_dir = _build_synthetic_fixture(Path(tmp))

            # Duplicate emp_id rows in SQLite must stay ambiguous, never auto-pick first row
            conn = sqlite3.connect(Path(tmp) / "dup_pk.db")
            conn.execute("CREATE TABLE employees (emp_id TEXT, name TEXT, role TEXT, department TEXT, email TEXT, manager_id TEXT, workstation_ip TEXT)")
            conn.executemany(
                "INSERT INTO employees VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("EMP-99", "Dup One", "Analyst", "Finance", "d1@mwi.in", None, "10.9.9.1"),
                    ("EMP-99", "Dup Two", "Manager", "Finance", "d2@mwi.in", None, "10.9.9.2"),
                ],
            )
            conn.commit()
            conn.close()
            dup_store = DuckDBStore(Path(tmp) / "dup_pk.duckdb")
            dup_store.import_sqlite_database(Path(tmp) / "dup_pk.db")
            dup_res = resolve_entity_records("EMP-99", store=dup_store, include_log_candidates=False)
            self.assertEqual(dup_res.resolution_status, "ambiguous")
            self.assertIsNone(dup_res.resolved_entity_id)

            # Small max_candidates=1 on multi-identity display name MUST still report 'ambiguous' (not 'candidate')
            ambig_capped = resolve_entity_records(
                "Kiran Verma",
                store=duck,
                slack_dir=slack_dir,
                include_log_candidates=False,
                max_candidates=1,
            )
            self.assertEqual(ambig_capped.resolution_status, "ambiguous")
            self.assertEqual(len(ambig_capped.candidate_matches), 1)
            self.assertIsNone(ambig_capped.resolved_entity_id)

            # Querying canonical EMP-14 directly resolves SQLite EMP-14 while surfacing email conflict warning
            emp14 = resolve_entity_records("EMP-14", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(emp14.resolution_status, "resolved")
            self.assertTrue(any("Email conflict" in w for w in emp14.ambiguity_details))

            # Conflicting email lookup directly via Tier 2 email (Slack U-14 claims wrong.slack@mwi.in vs EMP-14 real.conflict@mwi.in)
            em14 = resolve_entity_records("wrong.slack@mwi.in", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(em14.resolution_status, "conflict")
            self.assertIsNone(em14.resolved_entity_id)

            # Valid equivalent case/whitespace variations must NOT cause false non-merges across same identity
            var1 = resolve_entity_records("  EMP-12 ", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            var2 = resolve_entity_records("u-12", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(var1.resolved_entity_id, var2.resolved_entity_id)

            # Single-identity partial substring name stays candidate, never resolved; <3 char weak name returns unresolved
            part_sub = resolve_entity_records("emp10", store=duck, include_log_candidates=False)
            self.assertIn(part_sub.resolution_status, {"candidate", "unresolved"})
            self.assertIsNone(part_sub.resolved_entity_id)
            too_short = resolve_entity_records("Ki", store=duck, slack_dir=slack_dir, include_log_candidates=False)
            self.assertEqual(too_short.resolution_status, "unresolved")

            # Missing/unindexed Slack user with missing SQLite employee resolves only as slack_user
            # Unrelated tool output missing dir tolerance
            unres = resolve_entity_records("no_such_user@mwi.in", store=duck, include_log_candidates=False)
            self.assertEqual(unres.resolution_status, "unresolved")
            self.assertEqual(unres.classification, "not_found")
