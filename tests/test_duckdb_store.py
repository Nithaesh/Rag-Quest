"""Tests for DuckDB storage wrapper, SQLite snapshot verification, schema metadata, and serialization."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

from core.structured.duckdb_store import (
    DuckDBStore,
    DuckDBUnavailableError,
    compute_file_sha256,
    is_duckdb_available,
    read_sqlite_source_snapshot,
    sqlite_type_to_duckdb,
)
from core.structured.schema import (
    inspect_sqlite_schema_metadata,
    known_cross_source_candidates,
    parse_utc_timestamp,
    serialize_record,
    serialize_value,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_DB = PROJECT_ROOT / "data" / "raw" / "mwi_dataset" / "database" / "mwi_enterprise.db"


class _FakeNumpyScalar:
    """Minimal stand-in to verify NumPy-style .item() unwrapping without importing numpy."""

    __module__ = "numpy.mock"

    def item(self) -> int:
        return 42


class TestDuckDBStoreAndSchema(unittest.TestCase):
    """Verify Division 2 storage interfaces, SQLite snapshot checks, and type safety."""

    def test_serialization_and_utc_normalization(self) -> None:
        self.assertEqual(serialize_value(Decimal("1234.50")), "1234.50")
        self.assertIsNone(serialize_value(Decimal("NaN")))
        self.assertIsNone(serialize_value(float("nan")))
        self.assertIsNone(serialize_value(float("inf")))

        ist = timezone(timedelta(hours=5, minutes=30))
        dt = datetime(2026, 7, 1, 5, 30, 0, tzinfo=ist)
        self.assertEqual(serialize_value(dt), "2026-07-01T00:00:00Z")
        self.assertEqual(serialize_value(b"hello"), "hello")
        self.assertEqual(
            serialize_value(b"\xff\xfe"),
            {"encoding": "base64", "data": "//4="},
        )
        self.assertEqual(serialize_value(_FakeNumpyScalar()), 42)
        self.assertEqual(serialize_record({"amt": Decimal("99.95")}), {"amt": "99.95"})

        # Naive timestamps must remain ambiguous_no_tz, never silently forced to UTC
        naive = parse_utc_timestamp("2026-07-01T12:00:00")
        self.assertEqual(naive.status, "ambiguous_no_tz")
        self.assertIsNone(naive.utc_iso)

        offset = parse_utc_timestamp("2026-07-01T12:00:00+05:30")
        self.assertEqual(offset.status, "normalized_to_utc")
        self.assertEqual(offset.utc_iso, "2026-07-01T06:30:00Z")

        self.assertEqual(sqlite_type_to_duckdb("TEXT"), "VARCHAR")
        self.assertEqual(sqlite_type_to_duckdb("INTEGER"), "BIGINT")
        self.assertEqual(sqlite_type_to_duckdb("REAL"), "DOUBLE")

    def test_real_sqlite_snapshot_and_schema_metadata_read_only(self) -> None:
        if not REAL_DB.exists():
            self.skipTest("Official MWI dataset SQLite DB not present")

        sha_before = compute_file_sha256(REAL_DB)
        snapshot = read_sqlite_source_snapshot(REAL_DB, project_root=PROJECT_ROOT)
        sha_after = compute_file_sha256(REAL_DB)

        self.assertEqual(sha_before, sha_after)
        self.assertEqual(snapshot.source_relative_path, "data/raw/mwi_dataset/database/mwi_enterprise.db")
        self.assertEqual(len(snapshot.tables), 11)
        for tbl in snapshot.tables.values():
            self.assertGreater(tbl.row_count, 0)
            self.assertEqual(len(tbl.primary_key), 1)
            self.assertEqual(tbl.duplicate_pk_count, 0)
            self.assertEqual(tbl.pk_null_count, 0)

        sources, rels = inspect_sqlite_schema_metadata(REAL_DB, project_root=PROJECT_ROOT)
        self.assertEqual(len(sources), 11)
        declared = [r for r in rels if r.relationship_kind == "declared"]
        empirical = [r for r in rels if r.relationship_kind == "empirical"]
        self.assertEqual(len(declared), 12)
        self.assertTrue(all(r.trusted_join for r in declared))
        self.assertGreaterEqual(len(empirical), 1)
        self.assertTrue(all(not r.trusted_join for r in empirical))

        candidates = known_cross_source_candidates()
        self.assertTrue(all(r.relationship_kind == "candidate" and not r.trusted_join for r in candidates))

    def test_missing_sqlite_source_raises_cleanly(self) -> None:
        with self.assertRaises(FileNotFoundError):
            read_sqlite_source_snapshot(PROJECT_ROOT / "data" / "raw" / "nonexistent.db")

    def test_duckdb_unavailable_raises_explicit_error_without_faking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = DuckDBStore(Path(tmp) / "mwi.duckdb")
            with mock.patch("core.structured.duckdb_store.is_duckdb_available", return_value=False):
                with self.assertRaises(DuckDBUnavailableError):
                    store.initialize()

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_read_only_missing_duckdb_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = DuckDBStore(Path(tmp) / "does_not_exist.duckdb")
            with self.assertRaises(FileNotFoundError):
                store.list_tables()

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_duckdb_import_repeatable_and_parity_live(self) -> None:
        if not REAL_DB.exists():
            self.skipTest("Official MWI dataset SQLite DB not present")

        sha_before = compute_file_sha256(REAL_DB)
        with tempfile.TemporaryDirectory() as tmp:
            store = DuckDBStore(Path(tmp) / "mwi.duckdb")
            first = store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)
            second = store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

            self.assertEqual(first["table_count"], 11)
            self.assertEqual(second["table_count"], 11)
            self.assertEqual(first["tables"], second["tables"])
            self.assertEqual(first["source_sha256"], sha_before)
            self.assertEqual(len(store.list_tables()), 11)
            self.assertEqual(len(store.get_import_metadata()), 11)

            parity = store.verify_sqlite_parity(REAL_DB)
            self.assertTrue(parity["passed"], msg=str(parity["mismatches"]))
            self.assertEqual(parity["table_count_verified"], 11)
            for tbl_res in parity["tables"].values():
                self.assertTrue(tbl_res["row_count_match"])
                self.assertTrue(tbl_res["null_counts_match"])
                self.assertTrue(tbl_res["duplicate_pk_match"])
                self.assertTrue(tbl_res["pk_values_match"])
                self.assertTrue(tbl_res["pk_constraint_preserved"])
                self.assertTrue(tbl_res["metadata_match"])
                self.assertTrue(tbl_res["sample_row_match"])

            full_parity = store.verify_full_cell_parity(REAL_DB)
            self.assertTrue(full_parity["passed"], msg=str(full_parity["mismatches"]))
            self.assertEqual(sum(t["rows"] for t in full_parity["tables"].values()), 3299)

            # Representative analytical queries against DuckDB
            emp_rows = store.fetch_rows("SELECT COUNT(*) AS cnt FROM employees")
            self.assertEqual(emp_rows, [{"cnt": 60}])
            payout_rows = store.fetch_rows(
                "SELECT payout_id, creator_id, gross_inr, net_inr FROM payouts ORDER BY payout_id LIMIT 1"
            )
            self.assertEqual(len(payout_rows), 1)
            self.assertIn("payout_id", payout_rows[0])

        sha_after = compute_file_sha256(REAL_DB)
        self.assertEqual(sha_before, sha_after)

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_duckdb_mid_import_failure_rolls_back_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_db = tmp_dir / "synthetic_src.db"
            conn = sqlite3.connect(src_db)
            conn.execute("CREATE TABLE alpha (id TEXT PRIMARY KEY, val INTEGER NOT NULL)")
            conn.execute("CREATE TABLE beta (id TEXT PRIMARY KEY, val INTEGER NOT NULL)")
            conn.execute("INSERT INTO alpha VALUES ('A-1', 10)")
            conn.execute("INSERT INTO beta VALUES ('B-1', 20)")
            conn.commit()
            conn.close()

            duck_path = tmp_dir / "atomic.duckdb"
            store = DuckDBStore(duck_path)

            # Force a failure on the second table ("beta") on a fresh store
            orig_build = DuckDBStore._build_create_table_sql

            def fail_on_beta(tbl_snap):
                if tbl_snap.table_name == "beta":
                    return "INVALID SQL TO TRIGGER MID-IMPORT FAILURE"
                return orig_build(tbl_snap)

            with mock.patch.object(DuckDBStore, "_build_create_table_sql", side_effect=fail_on_beta):
                with self.assertRaises(Exception):
                    store.import_sqlite_database(src_db, project_root=tmp_dir)

            # Fresh DB must not contain partial table alpha or misleading metadata
            self.assertEqual(store.list_tables(), [])
            with store.connect(read_only=True) as dconn:
                meta_exists = dconn.execute(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?",
                    [store.METADATA_TABLE],
                ).fetchone()[0]
                if meta_exists:
                    self.assertEqual(store.get_import_metadata(), [])

            # Now succeed cleanly, then fail on re-import; previous state must remain intact
            store.import_sqlite_database(src_db, project_root=tmp_dir)
            self.assertEqual(store.list_tables(), ["alpha", "beta"])
            before_meta = store.get_import_metadata()

            with mock.patch.object(DuckDBStore, "_build_create_table_sql", side_effect=fail_on_beta):
                with self.assertRaises(Exception):
                    store.import_sqlite_database(src_db, project_root=tmp_dir)

            self.assertEqual(store.list_tables(), ["alpha", "beta"])
            self.assertEqual(store.get_import_metadata(), before_meta)

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_unrelated_duckdb_table_survives_sqlite_reimport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_db = tmp_dir / "src.db"
            conn = sqlite3.connect(src_db)
            conn.execute("CREATE TABLE items (id TEXT PRIMARY KEY, val INTEGER)")
            conn.execute("INSERT INTO items VALUES ('I-1', 7)")
            conn.commit()
            conn.close()

            store = DuckDBStore(tmp_dir / "preserve.duckdb")
            with store.connect(read_only=False) as dconn:
                dconn.execute("CREATE TABLE custom_unrelated (k VARCHAR, v INTEGER)")
                dconn.execute("INSERT INTO custom_unrelated VALUES ('keep', 99)")

            store.import_sqlite_database(src_db, project_root=tmp_dir)
            self.assertEqual(sorted(store.list_tables()), ["custom_unrelated", "items"])
            self.assertEqual(store.fetch_rows("SELECT * FROM custom_unrelated"), [{"k": "keep", "v": 99}])

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_concurrent_read_only_connections(self) -> None:
        if not REAL_DB.exists():
            self.skipTest("Official MWI dataset SQLite DB not present")
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as tmp:
            store = DuckDBStore(Path(tmp) / "concurrent.duckdb")
            store.import_sqlite_database(REAL_DB, project_root=PROJECT_ROOT)

            def run_q(tbl: str) -> int:
                rows = store.fetch_rows(f'SELECT COUNT(*) AS c FROM "{tbl}"')
                return int(rows[0]["c"])

            targets = ["employees", "creators", "payouts", "transactions"] * 2
            with ThreadPoolExecutor(max_workers=4) as pool:
                counts = list(pool.map(run_q, targets))
            self.assertEqual(counts, [60, 120, 300, 2500] * 2)

    @unittest.skipUnless(is_duckdb_available(), "duckdb package unavailable")
    def test_exhaustive_div2_edge_types_null_order_missing_table_and_repeat_drop(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_db = tmp_dir / "complex.db"
            conn = sqlite3.connect(src_db)
            conn.executescript(
                """
                CREATE TABLE empty_tbl (id TEXT PRIMARY KEY, val INTEGER);
                CREATE TABLE comp_tbl (a TEXT NOT NULL, b INTEGER NOT NULL, note TEXT, PRIMARY KEY (a, b));
                INSERT INTO comp_tbl VALUES ('A', 2, 'two'), ('A', 1, NULL);
                CREATE TABLE keyless_nulls (k TEXT, v REAL);
                INSERT INTO keyless_nulls VALUES (NULL, 1.5), ('Z', NULL), ('A', 2.25);
                CREATE TABLE "weird tbl" ("select" TEXT PRIMARY KEY, "has""q" BLOB);
                INSERT INTO "weird tbl" VALUES ('R1', X'0102FF');
                CREATE TABLE to_be_dropped (id TEXT PRIMARY KEY);
                INSERT INTO to_be_dropped VALUES ('D1');
                """
            )
            conn.commit()
            conn.close()

            store = DuckDBStore(tmp_dir / "complex.duckdb")
            store.import_sqlite_database(src_db, project_root=tmp_dir)
            with store.connect(read_only=False) as dconn:
                dconn.execute("CREATE TABLE unrelated_keep (x INTEGER)")
                dconn.execute("INSERT INTO unrelated_keep VALUES (7)")

            # Keyless table with NULLs + composite PK + weird quoted names + empty table must pass full cell parity
            parity = store.verify_sqlite_parity(src_db)
            self.assertTrue(parity["passed"], msg=str(parity["mismatches"]))
            full_parity = store.verify_full_cell_parity(src_db)
            self.assertTrue(full_parity["passed"], msg=str(full_parity["mismatches"]))

            # Concurrent read-only stress (8 workers, 24 reads)
            with ThreadPoolExecutor(max_workers=8) as pool:
                res = list(pool.map(lambda _: store.fetch_rows("SELECT COUNT(*) AS c FROM comp_tbl")[0]["c"], range(24)))
            self.assertEqual(res, [2] * 24)

            # Drop table in updated source SQLite and re-import; stale imported table must be cleaned, unrelated kept
            conn2 = sqlite3.connect(src_db)
            conn2.execute("DROP TABLE to_be_dropped")
            conn2.commit()
            conn2.close()
            store.import_sqlite_database(src_db, project_root=tmp_dir)
            self.assertNotIn("to_be_dropped", store.list_tables())
            self.assertIn("unrelated_keep", store.list_tables())

            # Deleting an imported table directly from DuckDB must make verify_full_cell_parity report passed=False cleanly
            with store.connect(read_only=False) as dconn:
                dconn.execute("DROP TABLE empty_tbl")
            bad_full = store.verify_full_cell_parity(src_db)
            self.assertFalse(bad_full["passed"])
            self.assertTrue(any("empty_tbl" in m for m in bad_full["mismatches"]))

            # Timestamp & type mapping edge cases
            self.assertEqual(parse_utc_timestamp("bad-cal-2026-02-30").status, "invalid")
            self.assertEqual(parse_utc_timestamp("").status, "missing")
            self.assertEqual(sqlite_type_to_duckdb("BLOB"), "BLOB")
            self.assertEqual(sqlite_type_to_duckdb("BOOLEAN"), "BOOLEAN")
            self.assertEqual(sqlite_type_to_duckdb("NUMERIC(10,2)"), "VARCHAR")


if __name__ == "__main__":
    unittest.main()
