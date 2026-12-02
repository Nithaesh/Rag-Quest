"""Evidence store unit & Division 3/4/5 integration tests (Division 5)."""

from __future__ import annotations

import math
import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from core.evidence.store import (
    MAX_CONTENT_CHARS,
    EvidenceStore,
    compute_derived_evidence_id,
    compute_source_evidence_id,
    make_derived_evidence,
    make_source_evidence,
)
from core.structured.duckdb_store import DuckDBStore, compute_file_sha256, is_duckdb_available
from core.structured.tools import build_timeline, run_validated_sql, search_logs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"
EMAILS_DIR = DATASET_ROOT / "emails"
SLACK_DIR = DATASET_ROOT / "slack"


class TestEvidenceStoreUnit(unittest.TestCase):
    """Cover deterministic IDs, namespaces, deduplication, bounding, and serialization."""

    def test_deterministic_ids_namespaces_duplicates_and_serialization(self) -> None:
        # 1 & 2. Same source_type + locator -> identical deterministic evidence_id
        id1 = compute_source_evidence_id("sql", "[SQL: payouts:PAY-8001]")
        id2 = compute_source_evidence_id("SQL", "[SQL: payouts:PAY-8001]")
        self.assertEqual(id1, id2)
        self.assertTrue(id1.startswith("EV-SRC-"))

        # 3. Different source types never collide even on identical locator string
        id_log = compute_source_evidence_id("log", "shared_ref:1")
        id_sql = compute_source_evidence_id("sql", "shared_ref:1")
        self.assertNotEqual(id_log, id_sql)

        # 4. Derived query & aggregate IDs differ cleanly from source evidence IDs
        q_id = compute_derived_evidence_id("derived_query_result", "query_result", "SELECT 1")
        a_id = compute_derived_evidence_id("derived_aggregate", "aggregate_result", "SELECT COUNT(*)")
        self.assertTrue(q_id.startswith("EV-QRY-"))
        self.assertTrue(a_id.startswith("EV-AGG-"))
        self.assertNotEqual(q_id, id1)
        self.assertNotEqual(a_id, q_id)

        # 6. Missing source locator rejected explicitly
        with self.assertRaises(ValueError):
            make_source_evidence(
                source_type="sql",
                original_source_id="payouts:PAY-1",
                original_locator="",
                content="bad",
            )

        # 7 & 9. Bounded content truncation + Decimal/date/timestamp/NaN/bytes safe serialization
        oversized = "A" * (MAX_CONTENT_CHARS + 500)
        ev = make_source_evidence(
            source_type="sql",
            original_source_id="payouts:PAY-8001",
            original_locator="[SQL: payouts:PAY-8001]",
            content=oversized,
            entity_ids=["CR-601"],
            structured_fields={
                "net_inr": Decimal("12345.6789"),
                "paid_date": date(2026, 10, 5),
                "ts_obj": datetime(2026, 10, 5, 11, 15, tzinfo=timezone.utc),
                "bad_float": float("nan"),
                "raw_blob": b"\xff\xfe",
            },
            timestamp_raw="2026-10-05T11:15:00Z",
        )
        self.assertTrue(ev.content_truncated)
        self.assertLessEqual(len(ev.content), MAX_CONTENT_CHARS)
        self.assertEqual(ev.structured_fields["net_inr"], "12345.6789")
        self.assertEqual(ev.structured_fields["paid_date"], "2026-10-05")
        self.assertEqual(ev.structured_fields["ts_obj"], "2026-10-05T11:15:00Z")
        self.assertIsNone(ev.structured_fields["bad_float"])
        self.assertEqual(ev.structured_fields["raw_blob"]["encoding"], "base64")
        self.assertEqual(ev.snapshot["snapshot_status"], "snapshot_missing")

        # 5. Duplicate insertion idempotently merges entity_ids without inflating store count
        store = EvidenceStore(investigation_id="inv-test")
        r1 = store.add(ev)
        self.assertTrue(r1["inserted"])
        ev_dup = make_source_evidence(
            source_type="sql",
            original_source_id="payouts:PAY-8001",
            original_locator="[SQL: payouts:PAY-8001]",
            content="same locator from another tool pass",
            entity_ids=["EMP-040"],
            event_id="SQL:payouts:PAY-8001:payout_disbursement",
        )
        r2 = store.add(ev_dup)
        self.assertFalse(r2["inserted"])
        self.assertTrue(r2["duplicate"])
        self.assertEqual(len(store), 1)
        stored = store.get(ev.evidence_id)
        assert stored is not None
        self.assertEqual(stored.entity_ids, ["CR-601", "EMP-040"])
        self.assertEqual(stored.event_id, "SQL:payouts:PAY-8001:payout_disbursement")

        # Derived aggregate keeps original_locator=None and projects cleanly to C shape
        agg_ev = make_derived_evidence(
            is_aggregate=True,
            exact_sql="SELECT COUNT(*) AS cnt FROM payouts",
            bound_parameters=[],
            result_data=[{"cnt": 300}],
            provenance_dict={"is_aggregate": True, "contributing_record_count": 300},
        )
        self.assertIsNone(agg_ev.original_locator)
        self.assertEqual(agg_ev.evidence_category, "derived_aggregate")
        c_dict = agg_ev.to_c_evidence_dict()
        self.assertTrue(c_dict["citation"].startswith("derived_aggregate:"))
        self.assertFalse(isinstance(ev.structured_fields["bad_float"], float) and math.isnan(ev.structured_fields["bad_float"]))


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestEvidenceStoreIntegrationWithDiv3And4(unittest.TestCase):
    """Verify Division 5 EvidenceStore ingests Div 3 SQL/Logs and Div 4 Timelines cleanly."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "ev_int.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_ingest_from_sql_aggregate_logs_and_timeline_without_mutation(self) -> None:
        sha_before = compute_file_sha256(REAL_DB)
        ev_store = EvidenceStore(investigation_id="inv-real-01")

        # Detail SQL tool result
        sql_res = run_validated_sql(
            self.store,
            "SELECT payout_id, creator_id, approved_by, net_inr FROM payouts WHERE payout_id = ?",
            params=["PAY-8001"],
            sqlite_path=REAL_DB,
        )
        ing_sql = ev_store.add_from_tool_response(sql_res)
        self.assertEqual(len(ing_sql["inserted_ids"]), 2)  # 1 derived_query_result + 1 [SQL: payouts:PAY-8001]

        # Aggregate SQL tool result -> ONLY derived_aggregate, no fake row locator
        agg_res = run_validated_sql(
            self.store,
            "SELECT COUNT(*) AS cnt, SUM(net_inr) AS total_net FROM payouts WHERE status = ?",
            params=["PAID"],
            sqlite_path=REAL_DB,
        )
        ing_agg = ev_store.add_from_tool_response(agg_res)
        self.assertEqual(len(ing_agg["inserted_ids"]), 1)
        agg_rec = ev_store.get(ing_agg["inserted_ids"][0])
        assert agg_rec is not None
        self.assertEqual(agg_rec.evidence_category, "derived_aggregate")
        self.assertIsNone(agg_rec.original_locator)

        # Log search tool result -> preserves [LOG: file:line]
        log_res = search_logs(LOGS_DIR, actor="EMP-020", limit=3, dataset_root=DATASET_ROOT)
        ing_log = ev_store.add_from_tool_response(log_res)
        self.assertEqual(len(ing_log["inserted_ids"]), 3)

        # Division 4 Timeline tool result -> preserves event_id + entity_ids + deduplicates PAY-8001 cleanly
        tl_res = build_timeline(
            ["EMP-040"],
            store=self.store,
            slack_dir=SLACK_DIR,
            emails_dir=EMAILS_DIR,
            dataset_root=DATASET_ROOT,
            limit=20,
        )
        ing_tl = ev_store.add_from_tool_response(tl_res)
        self.assertGreater(len(ing_tl["inserted_ids"]), 5)

        self.assertEqual(compute_file_sha256(REAL_DB), sha_before)
