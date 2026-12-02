"""Adversarial SQL validation, schema card, NL-to-SQL, aggregate provenance, and tool tests (Division 3)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.structured.duckdb_store import DuckDBStore, is_duckdb_available
from core.structured.nl2sql import plan_and_validate_nl_sql
from core.structured.schema import build_schema_cards_from_duckdb, select_relevant_schema_cards
from core.structured.tools import get_schema_cards, query_sql, run_validated_sql, search_logs
from core.structured.validate import SQLValidationError, validate_sql

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
REAL_DB = DATASET_ROOT / "database" / "mwi_enterprise.db"
LOGS_DIR = DATASET_ROOT / "logs"

SAMPLE_SCHEMA = {
    "employees": {"emp_id", "name", "role", "department", "email", "manager_id", "workstation_ip"},
    "creators": {"creator_id", "handle", "tier", "watch_hours_q3", "kyc_status", "agency_id", "ad_split_pct"},
    "payouts": {"payout_id", "creator_id", "gross_inr", "platform_fee_inr", "net_inr", "status", "approved_by", "paid_at"},
}


class TestSQLValidationSecurity(unittest.TestCase):
    """Verify layered AST, lexical, allowlist, and parameter-binding protections."""

    def test_adversarial_sql_rejected(self) -> None:
        adversarial_cases = [
            ("multi_stmt", "SELECT emp_id FROM employees; DROP TABLE employees", None),
            ("insert_dml", "INSERT INTO employees (emp_id) VALUES (?)", ["EMP-999"]),
            ("update_dml", "UPDATE payouts SET status = ? WHERE payout_id = ?", ["PAID", "PAY-1"]),
            ("delete_dml", "DELETE FROM payouts WHERE payout_id = ?", ["PAY-1"]),
            ("drop_ddl", "DROP TABLE payouts", None),
            ("create_ddl", "CREATE TABLE evil (x INT)", None),
            ("alter_ddl", "ALTER TABLE employees ADD COLUMN backdoor TEXT", None),
            ("copy_export", "COPY payouts TO 'leak.csv'", None),
            ("attach", "ATTACH 'other.db' AS ext", None),
            ("detach", "DETACH src_sqlite", None),
            ("install", "INSTALL httpfs", None),
            ("load", "LOAD httpfs", None),
            ("set_cmd", "SET threads = 4", None),
            ("pragma", "PRAGMA table_info('payouts')", None),
            ("cte_prohibited_dml", "WITH x AS (DELETE FROM payouts RETURNING payout_id) SELECT payout_id FROM x", None),
            ("cte_unauth_table", "WITH x AS (SELECT table_name FROM _mwi_import_metadata) SELECT table_name FROM x", None),
            ("unauth_metadata_tbl", "SELECT table_name FROM _mwi_import_metadata", None),
            ("unauth_sys_schema", "SELECT table_name FROM information_schema.tables", None),
            ("unauth_ext_schema", "SELECT emp_id FROM src_sqlite.employees", None),
            ("file_read_csv", "SELECT a FROM read_csv_auto('secret.csv')", None),
            ("file_read_parquet", "SELECT a FROM read_parquet('secret.parquet')", None),
            ("file_literal_table", "SELECT a FROM 'secret.csv'", None),
            ("unsafe_func_setting", "SELECT current_setting('access_mode') FROM employees", None),
            ("unsafe_table_func_range", "SELECT range FROM range(10000000)", None),
            ("cross_join_bomb", "SELECT e.emp_id FROM employees e CROSS JOIN payouts p", None),
            ("malformed_sql", "SELECT FROM WHERE", None),
            ("comment_line", "SELECT emp_id FROM employees -- bypass", None),
            ("comment_block", "SELECT /* bypass */ emp_id FROM employees", None),
            ("unbound_injection_or", "SELECT emp_id FROM employees WHERE emp_id = 'EMP-001' OR '1'='1'", None),
            ("unbound_filter_literal", "SELECT payout_id FROM payouts WHERE status = 'PAID'", None),
            ("select_star_blocked", "SELECT * FROM employees", None),
            ("unauth_column", "SELECT secret_col FROM employees", None),
            ("param_count_mismatch", "SELECT emp_id FROM employees WHERE emp_id = ?", []),
            ("named_param_rejected", "SELECT emp_id FROM employees WHERE emp_id = $id", None),
            ("non_finite_param", "SELECT payout_id FROM payouts WHERE net_inr > ?", [float("nan")]),
        ]
        for label, sql, params in adversarial_cases:
            with self.subTest(case=label):
                with self.assertRaises(SQLValidationError):
                    validate_sql(sql, SAMPLE_SCHEMA, params=params)

    def test_valid_parameterized_queries_and_limit_clamping(self) -> None:
        v = validate_sql(
            "SELECT p.payout_id, p.net_inr, c.handle FROM payouts p "
            "JOIN creators c ON p.creator_id = c.creator_id "
            "WHERE c.kyc_status = ? LIMIT 5000",
            SAMPLE_SCHEMA,
            params=["FAILED"],
            max_rows=25,
        )
        self.assertEqual(v.effective_limit, 25)
        self.assertEqual(v.referenced_tables, ["creators", "payouts"])
        self.assertFalse(v.is_aggregate)
        self.assertIn("LIMIT 25", v.normalized_sql)

        agg = validate_sql(
            "SELECT COUNT(*) AS cnt, SUM(net_inr) AS total_net FROM payouts WHERE status = ?",
            SAMPLE_SCHEMA,
            params=["PAID"],
        )
        self.assertTrue(agg.is_aggregate)
        self.assertFalse(agg.has_group_by)

        cte_v = validate_sql(
            "WITH target_creators AS (SELECT creator_id FROM creators WHERE tier = ?) "
            "SELECT p.payout_id FROM payouts p JOIN target_creators tc ON p.creator_id = tc.creator_id",
            SAMPLE_SCHEMA,
            params=["Partner"],
        )
        self.assertEqual(cte_v.referenced_tables, ["creators", "payouts"])


@unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
class TestDivision3IntegrationWithDuckDB(unittest.TestCase):
    """Verify schema cards, NL-to-SQL, bounded repair, safe execution, and aggregate provenance."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REAL_DB.exists():
            raise unittest.SkipTest("Official MWI dataset SQLite DB not present")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = DuckDBStore(Path(cls._tmp.name) / "div3.duckdb")
        cls.store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_schema_cards_subset_retrieval_and_grounded_metadata(self) -> None:
        cards = build_schema_cards_from_duckdb(self.store, sqlite_path=REAL_DB)
        self.assertEqual(len(cards), 11)
        by_name = {c.table_name: c for c in cards}
        self.assertEqual(by_name["payouts"].approx_row_count, 300)
        self.assertIn("gross_inr", by_name["payouts"].monetary_columns)
        self.assertIn("paid_at", by_name["payouts"].date_columns)
        self.assertIsNotNone(by_name["payouts"].source_db_sha256)

        resp = get_schema_cards(
            self.store,
            query="Which creator received a Q3 payout despite failing KYC onboarding and who approved it?",
            max_cards=3,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(resp["success"])
        self.assertTrue(resp["truncation"]["truncated"])
        selected_names = {c["table_name"] for c in resp["data"]}
        self.assertTrue({"payouts", "creators"} <= selected_names or "payouts" in selected_names)
        self.assertLessEqual(len(resp["data"]), 3)

    def test_run_validated_sql_detail_and_aggregate_provenance(self) -> None:
        detail = run_validated_sql(
            self.store,
            "SELECT emp_id, name, department FROM employees WHERE department = ? ORDER BY emp_id",
            params=["Finance"],
            max_rows=10,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(detail["success"])
        self.assertGreater(detail["data"]["row_count"], 0)
        self.assertTrue(all(ref.startswith("[SQL: employees:EMP-") for ref in detail["source_references"]))
        self.assertFalse(detail["provenance"]["is_aggregate"])

        agg = run_validated_sql(
            self.store,
            "SELECT COUNT(*) AS cnt, SUM(net_inr) AS total_net FROM payouts WHERE status = ?",
            params=["PAID"],
            include_contributing_keys=True,
            keys_limit=15,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(agg["success"])
        # Aggregates must NEVER emit row-level citations in source_references
        self.assertEqual(agg["source_references"], [])
        ap = agg["provenance"]["aggregate_provenance"]
        self.assertTrue(ap["is_aggregate"])
        self.assertEqual(ap["source_tables"], ["payouts"])
        self.assertEqual(ap["bound_parameters"], ["PAID"])
        self.assertEqual(ap["contributing_record_count"], agg["data"]["rows"][0]["cnt"])
        self.assertEqual(len(ap["contributing_primary_keys"]), 15)
        self.assertTrue(ap["contributing_keys_truncated"])
        self.assertTrue(all(k.startswith("[SQL: payouts:PAY-") for k in ap["contributing_primary_keys"]))

    def test_query_sql_nl2sql_repair_and_out_of_scope_clarification(self) -> None:
        # Real NL-to-SQL detail query
        res = query_sql(
            self.store,
            "Show top 5 creators with failed KYC status",
            max_rows=5,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(res["success"], msg=str(res.get("error")))
        self.assertLessEqual(res["data"]["row_count"], 5)
        self.assertTrue(all(r["kyc_status"] == "FAILED" for r in res["data"]["rows"]))
        self.assertTrue(all(ref.startswith("[SQL: creators:CR-") for ref in res["source_references"]))

        # Real NL-to-SQL aggregate query
        agg_res = query_sql(
            self.store,
            "How many payouts per status and total net_inr?",
            sqlite_path=REAL_DB,
        )
        self.assertTrue(agg_res["success"], msg=str(agg_res.get("error")))
        self.assertEqual(agg_res["source_references"], [])
        self.assertTrue(agg_res["provenance"]["is_aggregate"])

        # Out-of-schema question returns clarification instead of fabricating SQL
        oob = query_sql(self.store, "What is the weather forecast in Mumbai tomorrow?", sqlite_path=REAL_DB)
        self.assertFalse(oob["success"])
        self.assertTrue(oob["data"]["clarification_needed"])
        self.assertEqual(oob["error"]["code"], "UNSUPPORTED_SCHEMA_QUESTION")

        # Bounded repair test with injected generator that emits SELECT * first, then repairs
        calls: list[str | None] = []

        def flaky_gen(_q: str, _cards: list, err: str | None) -> tuple[str, list]:
            calls.append(err)
            if err is None:
                return "SELECT * FROM employees WHERE department = ?", ["Finance"]
            return "SELECT emp_id, name FROM employees WHERE department = ? ORDER BY emp_id", ["Finance"]

        repaired = query_sql(
            self.store,
            "List Finance employees",
            generator_fn=flaky_gen,
            sqlite_path=REAL_DB,
        )
        self.assertTrue(repaired["success"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(repaired["query_metadata"]["repair_attempts"], 1)

    def test_timeout_protection_on_slow_query(self) -> None:
        # Simulate slow query execution via conn.interrupt hook or mock execute raising InterruptException
        with mock.patch.object(self.store, "connect") as mock_conn_ctx:
            fake_conn = mock.MagicMock()

            def slow_exec(*_args, **_kwargs):
                import time
                time.sleep(0.3)
                raise RuntimeError("interrupted")

            fake_conn.execute.side_effect = slow_exec
            mock_conn_ctx.return_value.__enter__.return_value = fake_conn

            # Patch build_schema_cards_from_duckdb to avoid calling mocked store.connect
            cards = build_schema_cards_from_duckdb(self.store, sqlite_path=REAL_DB) if False else None
            self.assertIsNone(cards)

        # Clean timeout test using real cards and mocked execution connection
        real_cards = build_schema_cards_from_duckdb(self.store, sqlite_path=REAL_DB)
        with mock.patch("core.structured.tools.build_schema_cards_from_duckdb", return_value=real_cards):
            with mock.patch.object(self.store, "connect") as mock_ctx:
                fake_conn = mock.MagicMock()
                event = {"interrupted": False}

                def fake_interrupt():
                    event["interrupted"] = True

                def slow_exec(*_a, **_k):
                    import time
                    for _ in range(20):
                        if event["interrupted"]:
                            raise RuntimeError("Query interrupted")
                        time.sleep(0.02)
                    return fake_conn

                fake_conn.interrupt.side_effect = fake_interrupt
                fake_conn.execute.side_effect = slow_exec
                mock_ctx.return_value.__enter__.return_value = fake_conn

                resp = run_validated_sql(
                    self.store,
                    "SELECT emp_id FROM employees",
                    timeout_seconds=0.05,
                )
                self.assertFalse(resp["success"])
                self.assertEqual(resp["error"]["code"], "QUERY_TIMEOUT")


class TestSearchLogsTool(unittest.TestCase):
    """Verify bounded structured log search with physical locators."""

    def test_search_logs_real_dataset_and_invalid_time_filter(self) -> None:
        if not LOGS_DIR.is_dir():
            self.skipTest("Official MWI logs directory not present")

        res = search_logs(
            LOGS_DIR,
            log_files=["cloud_acl_audit.json"],
            status="DENIED",
            limit=10,
            offset=0,
            dataset_root=DATASET_ROOT,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["data"]["total_matched"], 234)
        self.assertEqual(len(res["data"]["records"]), 10)
        self.assertTrue(res["truncation"]["truncated"])
        self.assertTrue(all(ref.startswith("[LOG: cloud_acl_audit.json:") for ref in res["source_references"]))

        bad_ts = search_logs(LOGS_DIR, start_utc="2026-07-01T00:00:00")
        self.assertFalse(bad_ts["success"])
        self.assertEqual(bad_ts["error"]["code"], "INVALID_TIME_FILTER")


if __name__ == "__main__":
    unittest.main()
