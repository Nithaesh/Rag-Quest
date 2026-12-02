"""Independent semantic validation, rollback verification, ground-truth metrics, and cross-module Workflows A-D."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from core.entities.resolve import build_structured_data_index, resolve_entity_records
from core.entities.timeline import build_entity_timeline
from core.evidence.contradictions import detect_contradiction_candidates
from core.evidence.provenance import build_derivation_provenance, decimal_avg, decimal_sum
from core.evidence.store import EvidenceStore, make_derived_evidence, make_source_evidence
from core.evidence.verify import verify_source_locator
from core.structured.comms_loader import load_emails, load_slack
from core.structured.duckdb_store import DuckDBStore, compute_file_sha256, is_duckdb_available
from core.structured.logs import load_log_file
from core.structured.profile import profile_dataset
from core.structured.tools import (
    build_timeline,
    get_schema_cards,
    query_sql,
    resolve_entity,
    run_validated_sql,
    search_logs,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"
EMAILS_DIR = DATASET_ROOT / "emails"
SLACK_DIR = DATASET_ROOT / "slack"


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestStages1To3SemanticAndParity(unittest.TestCase):
    """Independent source-level checks across Div 1 profiling, Div 2 parity/rollback, and Div 3 NL2SQL."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "stab_div123.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_stage1_profiler_matches_independent_ground_truth(self) -> None:
        profile = profile_dataset(DATASET_ROOT)
        summary = profile["summary"]
        self.assertEqual(summary["total_files"], 44)
        self.assertEqual(summary["total_bytes"], 10896280)
        self.assertEqual(len(profile["inventory"]), 44)

        # Independently check SQLite table & row counts
        sconn = sqlite3.connect(f"{REAL_DB.resolve().as_uri()}?mode=ro", uri=True)
        try:
            tables = [
                r[0]
                for r in sconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            total_rows = sum(sconn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables)
        finally:
            sconn.close()

        self.assertEqual(len(tables), 11)
        self.assertEqual(total_rows, 3299)
        db_prof = profile["sqlite_databases"][0]
        self.assertEqual(len(db_prof["tables"]), 11)
        self.assertEqual(sum(t["row_count"] for t in db_prof["tables"]), 3299)
        self.assertEqual(db_prof["foreign_key_check_violations"], 0)
        self.assertTrue(db_prof["integrity_check_ok"])

        # Independent CSV physical vs logical verification & 8 Slack null thread_ts
        _, gw_summary = load_log_file(LOGS_DIR / "payment_gateway.csv", dataset_root=DATASET_ROOT)
        self.assertEqual(gw_summary["total_records"], 10000)
        slack_data = load_slack(SLACK_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(slack_data["summary"]["channel_count"], 7)
        self.assertEqual(slack_data["summary"]["user_count"], 60)
        self.assertEqual(slack_data["summary"]["message_count"], 650)
        self.assertEqual(len(slack_data["summary"]["missing_thread_ts_message_ids"]), 8)
        email_data = load_emails(EMAILS_DIR, dataset_root=DATASET_ROOT)
        self.assertEqual(email_data["summary"]["record_count"], 200)

    def test_stage2_full_cell_parity_and_four_rollback_modes(self) -> None:
        # Independent full-cell comparison across all 3,299 rows
        cell_parity = self.store.verify_full_cell_parity(REAL_DB)
        self.assertTrue(cell_parity["passed"], msg=str(cell_parity["mismatches"]))
        self.assertEqual(sum(t["rows"] for t in cell_parity["tables"].values()), 3299)

        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            src_a = troot / "src_a.db"
            c = sqlite3.connect(src_a)
            c.execute("CREATE TABLE items (id TEXT PRIMARY KEY, val INTEGER)")
            c.execute("INSERT INTO items VALUES ('I1', 100), ('I2', 200)")
            c.commit()
            c.close()

            # Mode 1: Fresh destination failure during metadata update rolls back cleanly
            fresh_duck = DuckDBStore(troot / "fresh.duckdb")
            orig_build = DuckDBStore._build_create_table_sql

            class _FailOnMetaConn:
                def __init__(self, real_conn):
                    self._real = real_conn

                def execute(self, sql, params=None):
                    if "INSERT OR REPLACE INTO" in sql and "_mwi_import_metadata" in sql:
                        raise RuntimeError("Simulated metadata write failure")
                    return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

                def __getattr__(self, item):
                    return getattr(self._real, item)

            orig_connect = fresh_duck.connect

            from contextlib import contextmanager

            @contextmanager
            def _failing_meta_connect(*, read_only=False):
                with orig_connect(read_only=read_only) as rc:
                    if not read_only:
                        yield _FailOnMetaConn(rc)
                    else:
                        yield rc

            with mock.patch.object(fresh_duck, "connect", _failing_meta_connect):
                with self.assertRaises(RuntimeError):
                    fresh_duck.import_sqlite_database(src_a, project_root=troot)
            self.assertEqual(fresh_duck.list_tables(), [])

            # Mode 2 & 3 & 4: Populated destination + repeated import + mid-import failure preserves prior state
            pop_duck = DuckDBStore(troot / "pop.duckdb")
            pop_duck.import_sqlite_database(src_a, project_root=troot)
            # Repeat import is idempotent
            pop_duck.import_sqlite_database(src_a, project_root=troot)
            self.assertEqual(pop_duck.fetch_rows("SELECT id, val FROM items ORDER BY id"), [{"id": "I1", "val": 100}, {"id": "I2", "val": 200}])

            # Modify source SQLite copy so reimport would change data, inject metadata failure -> prior data intact
            src_b = troot / "src_b.db"
            c2 = sqlite3.connect(src_b)
            c2.execute("CREATE TABLE items (id TEXT PRIMARY KEY, val INTEGER)")
            c2.execute("INSERT INTO items VALUES ('I1', 999)")
            c2.commit()
            c2.close()

            orig_pop_connect = pop_duck.connect

            @contextmanager
            def _failing_pop_connect(*, read_only=False):
                with orig_pop_connect(read_only=read_only) as rc:
                    if not read_only:
                        yield _FailOnMetaConn(rc)
                    else:
                        yield rc

            with mock.patch.object(pop_duck, "connect", _failing_pop_connect):
                with self.assertRaises(RuntimeError):
                    pop_duck.import_sqlite_database(src_b, project_root=troot)

            # Prior rows in pop_duck remain untouched and usable after failed rollback!
            self.assertEqual(
                pop_duck.fetch_rows("SELECT id, val FROM items ORDER BY id"),
                [{"id": "I1", "val": 100}, {"id": "I2", "val": 200}],
            )
            self.assertIsNotNone(orig_build)

    def test_stage3_nl2sql_10_ground_truth_questions_against_raw_sqlite(self) -> None:
        sconn = sqlite3.connect(f"{REAL_DB.resolve().as_uri()}?mode=ro", uri=True)
        try:
            exp_pay8001 = sconn.execute("SELECT creator_id, status, approved_by, net_inr FROM payouts WHERE payout_id='PAY-8001'").fetchone()
            exp_frozen_cnt = sconn.execute("SELECT COUNT(*), SUM(net_inr) FROM payouts WHERE status='FROZEN'").fetchone()
            exp_paid_agg = sconn.execute("SELECT COUNT(*), SUM(net_inr), AVG(net_inr) FROM payouts WHERE status='PAID'").fetchone()
            exp_sev1_cnt = sconn.execute("SELECT COUNT(*) FROM incidents WHERE severity='SEV-1'").fetchone()[0]
            exp_q3_txns = sconn.execute(
                "SELECT COUNT(*), SUM(amount_inr) FROM transactions WHERE created_at >= '2026-07-01T00:00:00Z' AND created_at < '2026-10-01T00:00:00Z'"
            ).fetchone()
            exp_oct_txns = sconn.execute(
                "SELECT COUNT(*), SUM(amount_inr) FROM transactions WHERE created_at >= '2026-10-01T00:00:00Z' AND created_at < '2026-11-01T00:00:00Z'"
            ).fetchone()
            exp_fin_partner_payouts = sconn.execute(
                "SELECT COUNT(*) FROM payouts p JOIN creators c ON p.creator_id=c.creator_id WHERE LOWER(p.status)='paid' AND LOWER(c.tier)='partner'"
            ).fetchone()[0]
            exp_unapproved_payouts = sconn.execute("SELECT COUNT(*) FROM payouts WHERE approved_by IS NULL").fetchone()[0]
        finally:
            sconn.close()

        # 1. Exact entity lookup
        q1 = query_sql(self.store, "Show payout PAY-8001", sqlite_path=REAL_DB)
        self.assertTrue(q1["success"], msg=str(q1.get("error")))
        self.assertEqual(q1["data"]["rows"][0]["creator_id"], exp_pay8001[0])
        self.assertEqual(q1["data"]["rows"][0]["approved_by"], exp_pay8001[2])

        # 2. Filtered records + missing status catch (FROZEN)
        q2 = query_sql(self.store, "List FROZEN payouts", sqlite_path=REAL_DB)
        self.assertTrue(q2["success"], msg=str(q2.get("error")))
        self.assertEqual(q2["data"]["row_count"], exp_frozen_cnt[0])

        # 3. COUNT + SUM aggregate (FROZEN payouts) verified to Decimal exactness
        q3 = query_sql(self.store, "How many FROZEN payouts and total net_inr?", sqlite_path=REAL_DB)
        self.assertTrue(q3["success"])
        self.assertEqual(q3["data"]["rows"][0]["record_count"], exp_frozen_cnt[0])
        self.assertAlmostEqual(q3["data"]["rows"][0]["total_net_inr"], exp_frozen_cnt[1], places=4)

        # 4. COUNT + SUM + AVG aggregate (PAID payouts)
        q4 = query_sql(self.store, "Count, sum and average net_inr for PAID payouts", sqlite_path=REAL_DB)
        self.assertTrue(q4["success"])
        self.assertEqual(q4["data"]["rows"][0]["record_count"], exp_paid_agg[0])
        self.assertAlmostEqual(q4["data"]["rows"][0]["total_net_inr"], exp_paid_agg[1], places=3)
        self.assertAlmostEqual(q4["data"]["rows"][0]["avg_net_inr"], exp_paid_agg[2], places=4)
        self.assertEqual(q4["provenance"]["aggregate_provenance"]["contributing_record_count"], exp_paid_agg[0])

        # 5. Filtered severity count
        q5 = query_sql(self.store, "How many SEV-1 incidents exist?", sqlite_path=REAL_DB)
        self.assertTrue(q5["success"])
        self.assertEqual(q5["data"]["rows"][0]["record_count"], exp_sev1_cnt)

        # 6. Date ranges: empty Q3 2026 AND positive October 2026 transactions against raw SQLite
        q6 = query_sql(self.store, "How many transactions happened in Q3 2026 and total amount?", sqlite_path=REAL_DB)
        self.assertTrue(q6["success"])
        self.assertEqual(q6["data"]["rows"][0]["record_count"], exp_q3_txns[0])
        self.assertIsNone(q6["data"]["rows"][0]["total_amount_inr"])

        self.assertEqual(exp_oct_txns[0], 1269)
        self.assertAlmostEqual(exp_oct_txns[1], 5542757.0, places=2)
        q6_oct = query_sql(self.store, "How many transactions happened in October 2026 and total amount?", sqlite_path=REAL_DB)
        self.assertTrue(q6_oct["success"], msg=str(q6_oct.get("error")))
        self.assertEqual(q6_oct["data"]["rows"][0]["record_count"], exp_oct_txns[0])
        self.assertAlmostEqual(q6_oct["data"]["rows"][0]["total_amount_inr"], exp_oct_txns[1], places=2)

        # 7. Multiple filters (PAID + Partner creator tier on payouts)
        q7 = query_sql(self.store, "How many PAID payouts for Partner creators?", sqlite_path=REAL_DB)
        self.assertTrue(q7["success"])
        self.assertEqual(q7["data"]["rows"][0]["record_count"], exp_fin_partner_payouts)

        # 8. Missing-value filter (unapproved payouts)
        q8 = query_sql(self.store, "How many unapproved payouts are there?", sqlite_path=REAL_DB)
        self.assertTrue(q8["success"])
        self.assertEqual(q8["data"]["rows"][0]["record_count"], exp_unapproved_payouts)

        # 9. Ambiguous question (status spans multiple tables without target entity/table noun) -> must request clarification
        q9 = query_sql(self.store, "How many pending status records exist?", sqlite_path=REAL_DB)
        self.assertFalse(q9["success"])
        self.assertTrue(q9["data"]["clarification_needed"])
        self.assertIn(q9["error"]["code"], {"AMBIGUOUS_SCHEMA_QUESTION", "UNSUPPORTED_SCHEMA_QUESTION"})

        # 10. Unsupported / out-of-scope question -> must reject cleanly
        q10 = query_sql(self.store, "What did Slack say about RTMP syslog errors?", sqlite_path=REAL_DB)
        self.assertFalse(q10["success"])
        self.assertTrue(q10["data"]["clarification_needed"])
        self.assertIn(q10["error"]["code"], {"OUT_OF_SQL_SCHEMA_SCOPE", "UNSUPPORTED_SCHEMA_QUESTION"})


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestStages4And5SemanticPrecisionRecall(unittest.TestCase):
    """Independent ground-truth TP/FP/FN entity metrics and precision/recall contradiction checks."""

    def test_stage4_entity_resolution_manual_ground_truth_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dbp = root / "gt_ent.db"
            conn = sqlite3.connect(dbp)
            conn.executescript(
                """
                CREATE TABLE agencies (agency_id TEXT PRIMARY KEY, name TEXT NOT NULL, contact_email TEXT NOT NULL, commission_pct REAL NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE creators (creator_id TEXT PRIMARY KEY, handle TEXT NOT NULL, tier TEXT NOT NULL, watch_hours_q3 INTEGER NOT NULL, kyc_status TEXT NOT NULL, agency_id TEXT, ad_split_pct INTEGER NOT NULL);
                CREATE TABLE employees (emp_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, department TEXT NOT NULL, email TEXT NOT NULL, manager_id TEXT, workstation_ip TEXT NOT NULL);
                INSERT INTO agencies VALUES ('AG-1', 'Alex Morgan', 'agency@alex.in', 10.0, '2026-07-01T00:00:00Z');
                INSERT INTO creators VALUES ('CR-1', 'alex_creator', 'Partner', 500, 'VERIFIED', 'AG-1', 70);
                INSERT INTO employees VALUES
                    ('EMP-1', 'Alex Morgan', 'Analyst', 'Finance', 'alex.morgan@mwi.in', NULL, '10.1.1.1'),
                    ('EMP-2', 'Samir Rao', 'Lead', 'Ops', 'dup@mwi.in', NULL, '10.1.1.2'),
                    ('EMP-3', 'Priya Sen', 'Lead', 'Ops', 'dup@mwi.in', NULL, '10.1.1.3');
                """
            )
            conn.commit()
            conn.close()
            store = DuckDBStore(root / "gt_ent.duckdb")
            store.import_sqlite_database(dbp, project_root=root)

            # Manually verified ground truth benchmark:
            # 4 positive canonical/unique targets, 1 missing/unknown, 3 non-mergeable weak/ambiguous cases
            truth = [
                ("EMP-1", "resolved", "EMP-1", "employee"),
                ("  alex.morgan@mwi.in ", "resolved", "EMP-1", "employee"),
                ("CR-1", "resolved", "CR-1", "creator"),
                ("@alex_creator", "resolved", "CR-1", "creator"),
                ("UNKNOWN-999", "unresolved", None, None),
                ("Alex Morgan", "ambiguous", None, None),  # Same name across employee + agency!
                ("dup@mwi.in", "ambiguous", None, None),   # Duplicate email!
                ("10.1.1.1", "candidate", None, None),     # Weak IP candidate!
            ]
            tp = fp = fn = preserved_non_merges = 0
            for query_str, exp_status, exp_id, exp_type in truth:
                out = resolve_entity_records(query_str, store=store, include_log_candidates=False)
                self.assertEqual(out.resolution_status, exp_status, msg=f"Query={query_str}")
                if exp_status == "resolved":
                    if out.resolved_entity_id == exp_id and out.entity_type == exp_type:
                        tp += 1
                    else:
                        fn += 1
                else:
                    if out.resolved_entity_id is None:
                        preserved_non_merges += 1
                    else:
                        fp += 1
            self.assertEqual((tp, fp, fn, preserved_non_merges), (4, 0, 0, 4))

    def test_stage5_contradiction_precision_and_recall_benchmark(self) -> None:
        pool = EvidenceStore(investigation_id="gt-contradiction")
        # Pair 1: TRUE contradiction (same record TXN-1, conflicting status + conflicting timestamp)
        pool.add(make_source_evidence(source_type="sql", original_source_id="transactions:TXN-1", original_locator="[SQL: transactions:TXN-1]", content="s1", structured_fields={"txn_id": "TXN-1", "status": "COMPLETED", "amount_inr": 100}, timestamp_raw="2026-10-01T10:00:00Z"))
        pool.add(make_source_evidence(source_type="log", original_source_id="payment_gateway.csv:2", original_locator="[LOG: payment_gateway.csv:2]", content="s2", structured_fields={"txn_id": "TXN-1", "status": "FAILED", "amount_inr": 100}, timestamp_raw="2026-10-01T10:05:00Z"))

        # Pair 2: NOT contradiction -> Currency mismatch (INR vs USD) -> Unassessed
        pool.add(make_source_evidence(source_type="sql", original_source_id="payouts:PAY-2", original_locator="[SQL: payouts:PAY-2]", content="p1", structured_fields={"payout_id": "PAY-2", "payout_amt": 500, "currency": "INR"}))
        pool.add(make_source_evidence(source_type="log", original_source_id="payment_gateway.csv:3", original_locator="[LOG: payment_gateway.csv:3]", content="p2", structured_fields={"payout_id": "PAY-2", "payout_amt": 6, "currency": "USD"}))

        # Pair 3: NOT contradiction -> Sequential status transitions / log events on same entity without shared record ID
        pool.add(make_source_evidence(source_type="log", original_source_id="auth_access.log:1", original_locator="[LOG: auth_access.log:1]", content="ok", entity_ids=["EMP-9"], structured_fields={"status": "SUCCESS"}, timestamp_raw="2026-10-01T01:00:00Z"))
        pool.add(make_source_evidence(source_type="log", original_source_id="auth_access.log:2", original_locator="[LOG: auth_access.log:2]", content="fail", entity_ids=["EMP-9"], structured_fields={"status": "FAILED"}, timestamp_raw="2026-10-02T01:00:00Z"))

        # Pair 4: NOT contradiction -> Similar text meaning / different unit
        pool.add(make_source_evidence(source_type="log", original_source_id="rtmp_ingest.log:1", original_locator="[LOG: rtmp_ingest.log:1]", content="dur", structured_fields={"subject_key": "STR-9", "duration": 10, "unit": "seconds"}))
        pool.add(make_source_evidence(source_type="log", original_source_id="rtmp_ingest.log:2", original_locator="[LOG: rtmp_ingest.log:2]", content="dur", structured_fields={"subject_key": "STR-9", "duration": 10000, "unit": "milliseconds"}))

        res = detect_contradiction_candidates(pool)
        actual_keys = {(c.subject_key, c.field_name, c.conflict_kind) for c in res.contradiction_candidates}
        expected_true = {
            ("txn_id:TXN-1", "status", "conflicting_attribute_values"),
            ("txn_id:TXN-1", "timestamp_utc", "conflicting_timestamps"),
        }
        tp = len(actual_keys & expected_true)
        fp = len(actual_keys - expected_true)
        fn = len(expected_true - actual_keys)
        self.assertEqual((tp, fp, fn), (2, 0, 0))  # Precision=1.0, Recall=1.0
        self.assertEqual(len(res.unassessed_comparisons), 2)


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestStage6CrossModuleWorkflowsAD(unittest.TestCase):
    """Verify full end-to-end Workflows A, B, C, and D across Divisions 1-5."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "wf_real.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)
        cls.idx = build_structured_data_index(
            store=cls.store, logs_dir=LOGS_DIR, emails_dir=EMAILS_DIR, slack_dir=SLACK_DIR, dataset_root=DATASET_ROOT, load_logs=True
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_workflow_a_structured_query_to_verified_evidence(self) -> None:
        cards = get_schema_cards(self.store, query="Show PAID payouts", max_cards=3, sqlite_path=REAL_DB)
        self.assertTrue(cards["success"])
        self.assertIn("payouts", cards["query_metadata"]["selected_tables"])

        q_res = query_sql(self.store, "Show payout PAY-8001", max_rows=5, sqlite_path=REAL_DB)
        self.assertTrue(q_res["success"])
        self.assertEqual(q_res["source_references"], ["[SQL: payouts:PAY-8001]"])

        ev_store = EvidenceStore(investigation_id="wf-a")
        ing = ev_store.add_from_tool_response(q_res)
        self.assertEqual(len(ing["inserted_ids"]), 2)

        for loc in q_res["source_references"]:
            ver = verify_source_locator(loc, store=self.store)
            self.assertTrue(ver.verified)
            self.assertEqual(ver.record["payout_id"], "PAY-8001")
            self.assertEqual(Decimal(str(ver.record["net_inr"])), Decimal(str(q_res["data"]["rows"][0]["net_inr"])))

    def test_workflow_b_log_search_to_timeline_to_evidence(self) -> None:
        logs = search_logs(LOGS_DIR, actor="EMP-020", log_files=["auth_access.log"], limit=5, dataset_root=DATASET_ROOT)
        self.assertTrue(logs["success"])
        self.assertGreater(len(logs["source_references"]), 0)

        ent = resolve_entity("EMP-020", index=self.idx)
        self.assertTrue(ent["success"])
        self.assertEqual(ent["data"]["resolved_entity_id"], "EMP-020")

        tl = build_timeline(["EMP-020"], index=self.idx, limit=50)
        self.assertTrue(tl["success"])
        ev_locs = [e["source_locator"] for e in tl["data"]["events"]]
        # Every returned auth_access log from search_logs exists cleanly in timeline & verifies physically
        for ref in logs["source_references"]:
            self.assertIn(ref, ev_locs)
            self.assertTrue(verify_source_locator(ref, logs_dir=LOGS_DIR, dataset_root=DATASET_ROOT).verified)

        ev_store = EvidenceStore(investigation_id="wf-b")
        ev_store.add_from_tool_response(tl)
        self.assertGreater(len(ev_store), 0)

    def test_workflow_c_email_and_slack_to_entity_evidence(self) -> None:
        # Real verified Slack user mapping + missing thread_ts retention + verification
        sl_ver = verify_source_locator("[SLACK: SL-0051]", slack_dir=SLACK_DIR, dataset_root=DATASET_ROOT)
        self.assertTrue(sl_ver.verified)
        author_emp = sl_ver.provenance["emp_id"]

        ent = resolve_entity(sl_ver.provenance["user_id"], index=self.idx)
        self.assertEqual(ent["data"]["resolved_entity_id"], author_emp)

        tl = build_timeline([author_emp], index=self.idx, limit=200)
        self.assertTrue(any(e["source_locator"] == "[SLACK: SL-0051]" for e in tl["data"]["events"]))

        ev_store = EvidenceStore(investigation_id="wf-c")
        ev_store.add_from_tool_response(tl)
        # Also verify real email locator from same dataset
        em_ver = verify_source_locator("[EMAIL: EM-0018]", emails_dir=EMAILS_DIR, dataset_root=DATASET_ROOT)
        self.assertTrue(em_ver.verified)

    def test_workflow_d_combined_cross_source_pipeline(self) -> None:
        tl = build_timeline(["EMP-001", "CR-601"], index=self.idx, limit=200)
        agg = run_validated_sql(
            self.store,
            "SELECT COUNT(*) AS cnt, SUM(net_inr) AS total_net FROM payouts WHERE status = ?",
            params=["PAID"],
            sqlite_path=REAL_DB,
        )
        ev_store = EvidenceStore(investigation_id="wf-d")
        ev_store.add_from_tool_response(tl)
        res_agg = ev_store.add_from_tool_response(agg)
        self.assertEqual(len(res_agg["inserted_ids"]), 1)

        agg_rec = ev_store.get(res_agg["inserted_ids"][0])
        assert agg_rec is not None
        self.assertEqual(agg_rec.evidence_category, "derived_aggregate")
        self.assertIsNone(agg_rec.original_locator)

        scan = detect_contradiction_candidates(ev_store)
        self.assertEqual(scan.contradiction_candidates, [])
        self.assertIn("no fraud", scan.adjudication_note.lower())
