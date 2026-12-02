"""Query derivation, aggregate provenance, Decimal precision, and timestamp policy tests (Division 5)."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from core.evidence.provenance import (
    build_derivation_provenance,
    decimal_avg,
    decimal_sum,
    sanitize_parameters,
)
from core.structured.duckdb_store import DuckDBStore, is_duckdb_available
from core.structured.tools import run_validated_sql

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_DB = PROJECT_ROOT / "data" / "raw" / "mwi_dataset" / "database" / "mwi_enterprise.db"


class TestProvenanceUnit(unittest.TestCase):
    """Cover SELECT, parameterized, CTE, COUNT/SUM/AVG, pagination, Decimal, UTC/ambiguous timestamps."""

    def test_select_cte_aggregates_pagination_decimal_and_timestamps(self) -> None:
        # 1 & 2 & 3. Basic SELECT, parameterized SELECT, and CTE provenance + parameter redaction
        sel_prov = build_derivation_provenance(
            exact_sql="SELECT emp_id FROM employees WHERE department = ?",
            bound_parameters=["Finance"],
            source_tables=["employees"],
            rows=[{"emp_id": "EMP-001"}],
            snapshot_info={"source_db_path": "db.sqlite", "source_db_sha256": "abc123", "imported_at_utc": "2026-10-01T00:00:00Z"},
            executed_at_utc="2026-10-05T12:00:00+05:30",
        )
        self.assertEqual(sel_prov.derivation_kind, "sql_select")
        self.assertEqual(sel_prov.result_type, "detail_rows")
        self.assertEqual(sel_prov.executed_at_utc, "2026-10-05T06:30:00Z")
        self.assertEqual(sel_prov.executed_timestamp_status, "normalized_to_utc")
        self.assertEqual(sel_prov.snapshot["snapshot_status"], "verified_snapshot")

        cte_prov = build_derivation_provenance(
            exact_sql="WITH paid AS (SELECT payout_id FROM payouts WHERE status = ?) SELECT payout_id FROM paid LIMIT 10",
            bound_parameters=["PAID"],
            source_tables=["payouts"],
            rows=[{"payout_id": "PAY-8001"}],
            is_cte=True,
        )
        self.assertEqual(cte_prov.derivation_kind, "sql_cte")
        # Missing snapshot flagged explicitly
        self.assertEqual(cte_prov.snapshot["snapshot_status"], "snapshot_missing")

        # Sensitive param scrubbing
        redacted = sanitize_parameters(["secret_token_val", "Finance"], param_names=["api_key", "department"])
        self.assertEqual(redacted, ["<REDACTED>", "Finance"])

        # 4, 5, 6, 11. Aggregate COUNT / SUM / AVG + exact Decimal arithmetic without float drift
        vals = [Decimal("0.10"), Decimal("0.20"), Decimal("1000000000000.03")]
        self.assertEqual(decimal_sum(vals), "1000000000000.33")
        self.assertEqual(decimal_avg([Decimal("10.00"), Decimal("20.00"), Decimal("30.00")]), "20.00")
        self.assertIsNone(decimal_avg([None, None]))

        # 7 & 8 & 14. Multiple contributing records + pagination + no invented aggregate citation
        keys = [f"[SQL: payouts:PAY-{8000 + i}]" for i in range(15)]
        agg_prov = build_derivation_provenance(
            exact_sql="SELECT COUNT(*) AS cnt, SUM(net_inr) AS total FROM payouts",
            bound_parameters=[],
            source_tables=["payouts"],
            rows=[{"cnt": 15, "total": Decimal("1000000000000.33")}],
            is_aggregate=True,
            contributing_record_count=15,
            contributing_primary_keys=keys,
            keys_limit=5,
            keys_offset=5,
        )
        self.assertEqual(agg_prov.derivation_kind, "sql_aggregate")
        self.assertEqual(agg_prov.result_type, "scalar_aggregate")
        self.assertEqual(agg_prov.result_rows[0]["total"], "1000000000000.33")
        self.assertEqual(agg_prov.contributing_record_count, 15)
        self.assertEqual(len(agg_prov.contributing_primary_keys), 5)
        self.assertEqual(agg_prov.contributing_primary_keys[0], "[SQL: payouts:PAY-8005]")
        self.assertTrue(agg_prov.contributing_keys_truncated)
        self.assertIn("never cite", agg_prov.citation_note.lower())

        # 9 & 13. Empty result + ambiguous timestamp status preserved (never guessed UTC)
        empty_agg = build_derivation_provenance(
            exact_sql="SELECT COUNT(*) AS cnt FROM payouts WHERE status = ?",
            bound_parameters=["NONEXISTENT"],
            source_tables=["payouts"],
            rows=[],
            is_aggregate=True,
            contributing_record_count=0,
            executed_at_utc="2026-10-10T10:00:00",
        )
        self.assertEqual(empty_agg.result_type, "empty_result")
        self.assertEqual(empty_agg.executed_timestamp_status, "ambiguous_no_tz")
        self.assertEqual(empty_agg.executed_at_utc, "2026-10-10T10:00:00")


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestProvenanceIntegrationWithDivision3(unittest.TestCase):
    """Verify aggregate provenance stays consistent between Division 3 tools and Division 5 model."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "prov_real.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_count_sum_avg_and_cte_consistency_with_division3(self) -> None:
        res = run_validated_sql(
            self.store,
            "SELECT COUNT(*) AS cnt, SUM(net_inr) AS total_net, AVG(net_inr) AS avg_net FROM payouts WHERE status = ?",
            params=["PAID"],
            keys_limit=10,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(res["success"], msg=str(res.get("error")))
        self.assertEqual(res["source_references"], [])
        agg = res["provenance"]["aggregate_provenance"]
        self.assertEqual(agg["contributing_record_count"], 233)
        self.assertEqual(len(agg["contributing_primary_keys"]), 10)
        self.assertTrue(agg["contributing_keys_truncated"])

        # Re-wrap via Division 5 provenance builder preserving exact metadata
        div5_prov = build_derivation_provenance(
            exact_sql=agg["exact_sql"],
            bound_parameters=agg["bound_parameters"],
            source_tables=agg["source_tables"],
            rows=res["data"]["rows"],
            is_aggregate=True,
            has_group_by=False,
            snapshot_info=res["provenance"]["snapshot"],
            executed_at_utc=agg["executed_at_utc"],
            contributing_record_count=agg["contributing_record_count"],
            contributing_primary_keys=agg["contributing_primary_keys"],
            keys_limit=agg["keys_limit"],
            contributing_keys_truncated=agg["contributing_keys_truncated"],
        )
        self.assertEqual(div5_prov.contributing_record_count, 233)
        self.assertTrue(div5_prov.contributing_keys_truncated)
        self.assertEqual(div5_prov.snapshot["snapshot_status"], "verified_snapshot")

    def test_exhaustive_div5_provenance_redaction_pagination_and_decimal_errors(self) -> None:
        # 1. Parameter redaction via sensitive param_names and string markers
        redacted = sanitize_parameters(
            ["safe-val", "my-api-secret", "Bearer tok123", Decimal("42.50")],
            param_names=["emp_id", "api_key", "query_param", "amount_inr"],
        )
        self.assertEqual(redacted, ["safe-val", "<REDACTED>", "<REDACTED>", "42.50"])
        self.assertEqual(sanitize_parameters(None), [])

        # 2. Pagination past end of keys -> empty slice & truncated=False
        tail_past = build_derivation_provenance(
            exact_sql="SELECT txn_id FROM transactions",
            contributing_record_count=5,
            contributing_primary_keys=[f"[SQL: transactions:TXN-{i}]" for i in range(5)],
            keys_limit=2,
            keys_offset=10,
        )
        self.assertEqual(tail_past.contributing_primary_keys, [])
        self.assertFalse(tail_past.contributing_keys_truncated)

        # 3. Empty rows -> empty_result both for detail query and aggregate query
        empty_agg = build_derivation_provenance(
            exact_sql="SELECT COUNT(*) AS c FROM transactions WHERE 1=0",
            rows=[],
            is_aggregate=True,
        )
        self.assertEqual(empty_agg.result_type, "empty_result")
        self.assertEqual(empty_agg.snapshot["snapshot_status"], "snapshot_missing")

        # 4. Decimal arithmetic rejects NaN/Infinity/garbage and handles all-None average
        self.assertEqual(decimal_sum([None, Decimal("1.25"), "2.75"]), "4.00")
        self.assertIsNone(decimal_avg([None, None]))
        with self.assertRaises(ValueError):
            decimal_sum([Decimal("NaN")])
        with self.assertRaises(ValueError):
            decimal_avg(["not-a-number"])
        with self.assertRaises(ValueError):
            decimal_avg([Decimal("Infinity")])
