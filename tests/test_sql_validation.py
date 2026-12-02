"""Adversarial SQL validation, schema card, NL-to-SQL, aggregate provenance, and tool tests (Division 3)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from decimal import Decimal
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
            ("unbound_between_literal", "SELECT payout_id FROM payouts WHERE net_inr BETWEEN 100 AND 5000", None),
            ("bare_true_predicate", "SELECT emp_id FROM employees WHERE TRUE", None),
            ("bare_or_literal", "SELECT emp_id FROM employees WHERE emp_id = ? OR 1", ["EMP-001"]),
            ("excessive_params", "SELECT emp_id FROM employees WHERE emp_id = ?", ["EMP-001"] * 101),
            ("oversized_sql", "SELECT emp_id FROM employees WHERE emp_id IN (" + ",".join(["?"] * 4500) + ")", None),
            ("too_many_ctes", "WITH a AS (SELECT emp_id FROM employees), b AS (SELECT emp_id FROM a), c AS (SELECT emp_id FROM b), d AS (SELECT emp_id FROM c) SELECT emp_id FROM d", None),
            ("too_many_joins", "SELECT a.emp_id FROM employees a JOIN employees b ON a.emp_id = b.emp_id JOIN employees c ON a.emp_id = c.emp_id JOIN employees d ON a.emp_id = d.emp_id JOIN employees e ON a.emp_id = e.emp_id JOIN employees f ON a.emp_id = f.emp_id JOIN employees g ON a.emp_id = g.emp_id", None),
            ("select_star_blocked", "SELECT * FROM employees", None),
            ("table_star_blocked", "SELECT payouts.* FROM payouts", None),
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

        quoted_v = validate_sql(
            'SELECT "EMP_ID", "NAME" FROM "EMPLOYEES" WHERE "DEPARTMENT" = ?',
            SAMPLE_SCHEMA,
            params=["Finance"],
        )
        self.assertEqual(quoted_v.referenced_tables, ["employees"])

        # Compound AND / OR predicates + UNION regression check
        compound_v = validate_sql(
            "SELECT payout_id, net_inr FROM payouts WHERE status = ? AND (net_inr >= ? OR approved_by = ?)",
            SAMPLE_SCHEMA,
            params=["PAID", 1000, "EMP-040"],
        )
        self.assertEqual(compound_v.referenced_tables, ["payouts"])

        union_v = validate_sql(
            "SELECT emp_id AS actor_id FROM employees WHERE department = ? "
            "UNION ALL SELECT creator_id AS actor_id FROM creators WHERE tier = ?",
            SAMPLE_SCHEMA,
            params=["Finance", "Partner"],
        )
        self.assertEqual(union_v.referenced_tables, ["creators", "employees"])

    def test_exhaustive_div3_validator_exact_boundaries_params_and_adversarial(self) -> None:
        # Exact boundary checks: limit vs limit + 1
        sql_100 = "SELECT emp_id FROM employees WHERE emp_id IN (" + ",".join(["?"] * 100) + ")"
        self.assertEqual(len(validate_sql(sql_100, SAMPLE_SCHEMA, params=["EMP-1"] * 100).params), 100)
        with self.assertRaises(SQLValidationError) as ctx_p:
            validate_sql("SELECT emp_id FROM employees WHERE emp_id = ?", SAMPLE_SCHEMA, params=["E"] * 101)
        self.assertEqual(ctx_p.exception.code, "PARAM_LIMIT_EXCEEDED")

        # 5 JOINs allowed, 6 JOINs rejected
        joins_5 = "SELECT e0.emp_id FROM employees e0 " + " ".join(
            f"JOIN employees e{i} ON e0.emp_id = e{i}.emp_id" for i in range(1, 6)
        )
        self.assertEqual(validate_sql(joins_5, SAMPLE_SCHEMA).referenced_tables, ["employees"])
        joins_6 = joins_5 + " JOIN employees e6 ON e0.emp_id = e6.emp_id"
        with self.assertRaises(SQLValidationError) as ctx_j:
            validate_sql(joins_6, SAMPLE_SCHEMA)
        self.assertEqual(ctx_j.exception.code, "RESOURCE_LIMIT_JOINS")

        # 3 CTEs allowed, 4 CTEs rejected
        ctes_3 = "WITH a AS (SELECT emp_id FROM employees), b AS (SELECT emp_id FROM a), c AS (SELECT emp_id FROM b) SELECT emp_id FROM c"
        self.assertEqual(validate_sql(ctes_3, SAMPLE_SCHEMA).referenced_tables, ["employees"])
        ctes_4 = ctes_3.replace(" SELECT emp_id FROM c", ", d AS (SELECT emp_id FROM c) SELECT emp_id FROM d")
        with self.assertRaises(SQLValidationError) as ctx_c:
            validate_sql(ctes_4, SAMPLE_SCHEMA)
        self.assertEqual(ctx_c.exception.code, "RESOURCE_LIMIT_CTES")

        # 3 scalar subqueries allowed, 4 rejected
        sub_3 = "SELECT emp_id FROM employees WHERE emp_id IN (SELECT emp_id FROM employees) AND emp_id IN (SELECT emp_id FROM employees) AND emp_id IN (SELECT emp_id FROM employees)"
        self.assertEqual(validate_sql(sub_3, SAMPLE_SCHEMA).referenced_tables, ["employees"])
        sub_4 = sub_3 + " AND emp_id IN (SELECT emp_id FROM employees)"
        with self.assertRaises(SQLValidationError) as ctx_s:
            validate_sql(sub_4, SAMPLE_SCHEMA)
        self.assertEqual(ctx_s.exception.code, "RESOURCE_LIMIT_SUBQUERIES")

        # Exact 8000 char boundary & ABSOLUTE_MAX_ROWS=500 clamp & invalid limits
        base_q = "SELECT emp_id FROM employees"
        suffix_q = " LIMIT 10"
        pad_8000 = base_q + (" " * (8000 - len(base_q) - len(suffix_q))) + suffix_q
        self.assertEqual(len(pad_8000), 8000)
        self.assertEqual(validate_sql(pad_8000, SAMPLE_SCHEMA).effective_limit, 10)
        pad_8001 = base_q + (" " * (8001 - len(base_q) - len(suffix_q))) + suffix_q
        self.assertEqual(len(pad_8001), 8001)
        with self.assertRaises(SQLValidationError) as ctx_len:
            validate_sql(pad_8001, SAMPLE_SCHEMA)
        self.assertEqual(ctx_len.exception.code, "SQL_TOO_LONG")
        self.assertEqual(validate_sql("SELECT emp_id FROM employees", SAMPLE_SCHEMA, max_rows=9999).effective_limit, 500)
        for bad_lim in ("SELECT emp_id FROM employees LIMIT 0", "SELECT emp_id FROM employees LIMIT -1", "SELECT emp_id FROM employees LIMIT 1.5"):
            with self.assertRaises(SQLValidationError) as ctx_l:
                validate_sql(bad_lim, SAMPLE_SCHEMA)
            self.assertEqual(ctx_l.exception.code, "INVALID_LIMIT")

        # Additional adversarial & param edge cases (NUL byte, bad param container, Decimal NaN, GLOB/SIMILAR TO unbound literal, CTE SELECT *)
        for bad_sql, bad_params, expected_code in [
            ("SELECT emp_id FROM employees\x00", None, "INVALID_SQL_CHAR"),
            ("SELECT emp_id FROM employees WHERE emp_id = ?", "EMP-1", "INVALID_PARAMS"),
            ("SELECT emp_id FROM employees WHERE emp_id = ?", {"id": "EMP-1"}, "INVALID_PARAMS"),
            ("SELECT payout_id FROM payouts WHERE net_inr > ?", [Decimal("NaN")], "INVALID_PARAM_VALUE"),
            ("SELECT payout_id FROM payouts WHERE net_inr > ?", [float("inf")], "INVALID_PARAM_VALUE"),
            ("SELECT emp_id FROM employees WHERE emp_id GLOB 'EMP*'", None, "UNBOUND_FILTER_LITERAL"),
            ("SELECT emp_id FROM employees WHERE emp_id SIMILAR TO 'EMP.*'", None, "UNAUTHORIZED_FUNCTION"),
            ("WITH a AS (SELECT * FROM employees) SELECT emp_id FROM a", None, "SELECT_STAR_PROHIBITED"),
        ]:
            with self.subTest(bad_sql=bad_sql):
                with self.assertRaises(SQLValidationError) as ctx_a:
                    validate_sql(bad_sql, SAMPLE_SCHEMA, params=bad_params)
                self.assertEqual(ctx_a.exception.code, expected_code)

        # Valid semicolon at end & semicolon inside param value & finite Decimal param
        semi_v = validate_sql("SELECT emp_id FROM employees WHERE emp_id = ?;", SAMPLE_SCHEMA, params=["A;B"])
        self.assertEqual(semi_v.params, ["A;B"])
        dec_v = validate_sql("SELECT payout_id FROM payouts WHERE net_inr > ?", SAMPLE_SCHEMA, params=[Decimal("12.34")])
        self.assertEqual(dec_v.params, ["12.34"])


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

        # Verify CTE aggregate provenance preserves WITH parameters accurately
        cte_agg = run_validated_sql(
            self.store,
            "WITH target_creators AS (SELECT creator_id FROM creators WHERE tier = ?) "
            "SELECT COUNT(*) AS cnt FROM payouts p JOIN target_creators tc ON p.creator_id = tc.creator_id",
            params=["Partner"],
            sqlite_path=REAL_DB,
        )
        self.assertTrue(cte_agg["success"], msg=str(cte_agg.get("error")))
        cte_ap = cte_agg["provenance"]["aggregate_provenance"]
        self.assertEqual(cte_ap["contributing_record_count"], cte_agg["data"]["rows"][0]["cnt"])
        self.assertGreater(cte_ap["contributing_record_count"], 0)
        self.assertGreater(len(cte_ap["contributing_primary_keys"]), 0)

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

        # Exhaustive repair cap + empty question + deterministic October 2026 positive aggregation vs raw SQLite
        empty_q = query_sql(self.store, "   ", sqlite_path=REAL_DB)
        self.assertFalse(empty_q["success"])
        self.assertEqual(empty_q["error"]["code"], "EMPTY_QUESTION")

        def always_star(_q: str, _c: list, _e: str | None) -> tuple[str, list]:
            return "SELECT * FROM employees", []

        exhausted = query_sql(
            self.store,
            "List employees",
            max_repairs=1,
            generator_fn=always_star,
            sqlite_path=REAL_DB,
        )
        self.assertFalse(exhausted["success"])
        self.assertEqual(exhausted["query_metadata"]["repair_attempts"], 1)
        self.assertEqual(exhausted["error"]["code"], "SELECT_STAR_PROHIBITED")

        # Positive October 2026 transaction aggregation verified directly against raw SQLite (?mode=ro)
        sconn = sqlite3.connect(f"{REAL_DB.resolve().as_uri()}?mode=ro", uri=True)
        try:
            exp_oct_cnt, exp_oct_sum = sconn.execute(
                "SELECT COUNT(*), SUM(amount_inr) FROM transactions "
                "WHERE created_at >= '2026-10-01T00:00:00Z' AND created_at < '2026-11-01T00:00:00Z'"
            ).fetchone()
        finally:
            sconn.close()
        self.assertEqual(exp_oct_cnt, 1269)
        self.assertAlmostEqual(exp_oct_sum, 5542757.0, places=2)

        oct_res = query_sql(
            self.store,
            "How many transactions happened in October 2026 and total amount?",
            sqlite_path=REAL_DB,
        )
        self.assertTrue(oct_res["success"], msg=str(oct_res.get("error")))
        self.assertEqual(oct_res["source_references"], [])
        self.assertEqual(oct_res["data"]["rows"][0]["record_count"], exp_oct_cnt)
        self.assertAlmostEqual(oct_res["data"]["rows"][0]["total_amount_inr"], exp_oct_sum, places=2)
        self.assertEqual(oct_res["provenance"]["aggregate_provenance"]["contributing_record_count"], exp_oct_cnt)

        # Deterministic repair branch via plan_and_validate_nl_sql (single-card SELECT * -> explicit columns)
        emp_cards = select_relevant_schema_cards(
            build_schema_cards_from_duckdb(self.store, sqlite_path=REAL_DB),
            tables=["employees"],
            max_cards=1,
        )
        with mock.patch(
            "core.structured.nl2sql._deterministic_sql_generator",
            return_value=("SELECT * FROM employees WHERE department = ?", ["Finance"]),
        ):
            auto_rep = plan_and_validate_nl_sql("List employees in Finance", emp_cards, max_cards=1)
        self.assertTrue(auto_rep.success)
        self.assertEqual(auto_rep.repair_attempts, 1)
        self.assertIsNotNone(auto_rep.validated_sql)
        self.assertNotIn("*", auto_rep.validated_sql.normalized_sql)

    def test_real_duckdb_timeout_interruption_and_concurrent_isolation(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import time

        # Real expensive multi-way DuckDB self-join on transactions (2500 rows joined on item_type & status)
        expensive_sql = (
            "SELECT a.txn_id, b.txn_id AS b_id "
            "FROM transactions a "
            "JOIN transactions b ON a.item_type = b.item_type "
            "JOIN transactions c ON a.status = c.status "
            "ORDER BY a.amount_inr DESC LIMIT 10"
        )
        fast_sql = "SELECT emp_id, department FROM employees WHERE department = ? ORDER BY emp_id LIMIT 10"

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            slow_future = pool.submit(
                run_validated_sql,
                self.store,
                expensive_sql,
                timeout_seconds=0.05,
                sqlite_path=REAL_DB,
            )
            fast_futures = [
                pool.submit(
                    run_validated_sql,
                    self.store,
                    fast_sql,
                    params=["Finance"],
                    timeout_seconds=5.0,
                    sqlite_path=REAL_DB,
                )
                for _ in range(3)
            ]
            slow_resp = slow_future.result(timeout=10)
            fast_resps = [f.result(timeout=10) for f in fast_futures]

        elapsed = time.perf_counter() - t0
        self.assertFalse(slow_resp["success"])
        self.assertEqual(slow_resp["error"]["code"], "QUERY_TIMEOUT")
        self.assertLess(elapsed, 3.0)

        # Concurrent fast queries must succeed without accidental interruption
        for fresp in fast_resps:
            self.assertTrue(fresp["success"], msg=str(fresp.get("error")))
            self.assertGreater(fresp["data"]["row_count"], 0)

        # Store remains fully usable on subsequent read-only queries after real interruption
        after_resp = run_validated_sql(
            self.store,
            "SELECT COUNT(*) AS cnt FROM payouts WHERE status = ?",
            params=["PAID"],
            sqlite_path=REAL_DB,
        )
        self.assertTrue(after_resp["success"])
        self.assertGreater(after_resp["data"]["rows"][0]["cnt"], 0)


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
