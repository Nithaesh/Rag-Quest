"""DuckDB analytical storage layer and SQLite-to-DuckDB parity verification (Division 2)."""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from core.structured.schema import serialize_record


class DuckDBUnavailableError(RuntimeError):
    """Raised when the duckdb Python package is not installed in the active environment."""


def is_duckdb_available() -> bool:
    """Return True if the duckdb package can be imported in this environment."""
    return importlib.util.find_spec("duckdb") is not None


def _require_duckdb() -> Any:
    if not is_duckdb_available():
        raise DuckDBUnavailableError(
            "duckdb package is not installed in the active environment. "
            "Install duckdb (or provide an approved offline wheel) before running DuckDB storage operations."
        )
    import duckdb  # type: ignore[import-not-found]

    return duckdb


def compute_file_sha256(file_path: str | Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found for SHA-256 computation: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_or_name(path: Path, project_root: Path | None) -> str:
    if project_root is not None:
        try:
            return path.resolve().relative_to(project_root.resolve()).as_posix()
        except ValueError:
            pass
    return path.name


def _quote_ident(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'


def sqlite_type_to_duckdb(sqlite_type: str) -> str:
    """Map declared SQLite affinity/type names deterministically to DuckDB types."""
    upper = (sqlite_type or "").strip().upper()
    if "INT" in upper:
        return "BIGINT"
    if any(tok in upper for tok in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    if "BOOL" in upper:
        return "BOOLEAN"
    if "BLOB" in upper:
        return "BLOB"
    return "VARCHAR"


@dataclass(frozen=True)
class SQLiteTableSnapshot:
    """Read-only baseline snapshot of one SQLite table for DuckDB import verification."""

    table_name: str
    row_count: int
    primary_key: list[str]
    column_types: dict[str, str]
    column_notnull: dict[str, bool]
    null_counts: dict[str, int]
    pk_null_count: int
    duplicate_pk_count: int
    sample_first_row: dict[str, Any] | None
    sample_last_row: dict[str, Any] | None


@dataclass(frozen=True)
class SQLiteSourceSnapshot:
    """Read-only snapshot of an entire SQLite database before/after DuckDB import."""

    source_relative_path: str
    source_sha256: str
    captured_at_utc: str
    tables: dict[str, SQLiteTableSnapshot]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_relative_path": self.source_relative_path,
            "source_sha256": self.source_sha256,
            "captured_at_utc": self.captured_at_utc,
            "tables": {k: asdict(v) for k, v in self.tables.items()},
        }


def read_sqlite_source_snapshot(
    sqlite_path: str | Path,
    project_root: str | Path | None = None,
) -> SQLiteSourceSnapshot:
    """Capture a strictly read-only snapshot of every user table in sqlite_path."""
    db_path = Path(sqlite_path)
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite source database not found: {db_path}")

    root_path = Path(project_root) if project_root is not None else None
    sha256 = compute_file_sha256(db_path)
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        table_names = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        snapshots: dict[str, SQLiteTableSnapshot] = {}
        for tname in table_names:
            qt = _quote_ident(tname)
            row_count = int(cur.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0])
            pragma_cols = cur.execute(f"PRAGMA table_info({qt})").fetchall()
            col_types: dict[str, str] = {}
            col_notnull: dict[str, bool] = {}
            null_counts: dict[str, int] = {}
            pk_pairs: list[tuple[int, str]] = []
            for _, cname, ctype, notnull, _, pk_pos in pragma_cols:
                qc = _quote_ident(cname)
                col_types[cname] = ctype or "TEXT"
                col_notnull[cname] = bool(notnull)
                null_counts[cname] = int(
                    cur.execute(f"SELECT COUNT(*) FROM {qt} WHERE {qc} IS NULL").fetchone()[0]
                )
                if pk_pos > 0:
                    pk_pairs.append((int(pk_pos), cname))
            pk_pairs.sort(key=lambda item: item[0])
            pk_cols = [name for _, name in pk_pairs]

            dup_pk = 0
            pk_null_cnt = 0
            if pk_cols:
                pk_expr = ", ".join(_quote_ident(c) for c in pk_cols)
                null_pred = " OR ".join(f"{_quote_ident(c)} IS NULL" for c in pk_cols)
                pk_null_cnt = int(cur.execute(f"SELECT COUNT(*) FROM {qt} WHERE {null_pred}").fetchone()[0])
                distinct_pk = int(
                    cur.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {pk_expr} FROM {qt})").fetchone()[0]
                )
                dup_pk = row_count - distinct_pk

            order_asc = (
                " ORDER BY " + ", ".join(_quote_ident(c) for c in pk_cols)
                if pk_cols
                else ""
            )
            order_desc = (
                " ORDER BY " + ", ".join(f"{_quote_ident(c)} DESC" for c in pk_cols)
                if pk_cols
                else ""
            )
            first = cur.execute(f"SELECT * FROM {qt}{order_asc} LIMIT 1").fetchone()
            last = cur.execute(f"SELECT * FROM {qt}{order_desc} LIMIT 1").fetchone()
            sample_first = serialize_record(dict(first)) if first is not None else None
            sample_last = serialize_record(dict(last)) if last is not None else None

            snapshots[tname] = SQLiteTableSnapshot(
                table_name=tname,
                row_count=row_count,
                primary_key=pk_cols,
                column_types=col_types,
                column_notnull=col_notnull,
                null_counts=null_counts,
                pk_null_count=pk_null_cnt,
                duplicate_pk_count=dup_pk,
                sample_first_row=sample_first,
                sample_last_row=sample_last,
            )

        return SQLiteSourceSnapshot(
            source_relative_path=_relative_or_name(db_path, root_path),
            source_sha256=sha256,
            captured_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            tables=snapshots,
        )
    finally:
        conn.close()


class DuckDBStore:
    """Controlled DuckDB storage wrapper supporting atomic SQLite import and parity checks."""

    METADATA_TABLE = "_mwi_import_metadata"

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connect(self, *, read_only: bool = False) -> Iterator[Any]:
        """Open a dedicated short-lived DuckDB connection to avoid cross-request sharing."""
        duckdb = _require_duckdb()
        if not read_only:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.db_path.exists():
            raise FileNotFoundError(f"DuckDB store file does not exist: {self.db_path}")

        conn = duckdb.connect(str(self.db_path), read_only=read_only)
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _ensure_sqlite_extension(conn: Any) -> None:
        try:
            conn.execute("LOAD sqlite;")
        except Exception:
            try:
                conn.execute("INSTALL sqlite; LOAD sqlite;")
            except Exception as exc:
                raise RuntimeError(
                    f"Failed to load or install DuckDB 'sqlite' extension (offline or proxy restriction): {exc}"
                ) from exc

    @staticmethod
    def _create_metadata_table(conn: Any, table_name: str) -> None:
        qt = _quote_ident(table_name)
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {qt} (
                table_name VARCHAR PRIMARY KEY,
                source_db_path VARCHAR NOT NULL,
                source_db_sha256 VARCHAR NOT NULL,
                primary_key_cols VARCHAR NOT NULL,
                row_count BIGINT NOT NULL,
                imported_at_utc VARCHAR NOT NULL
            )
            """
        )

    @staticmethod
    def _build_create_table_sql(tbl_snap: SQLiteTableSnapshot) -> str:
        qt = _quote_ident(tbl_snap.table_name)
        col_defs: list[str] = []
        can_enforce_pk = (
            bool(tbl_snap.primary_key)
            and tbl_snap.duplicate_pk_count == 0
            and tbl_snap.pk_null_count == 0
        )
        pk_set = set(tbl_snap.primary_key)
        for cname, stype in tbl_snap.column_types.items():
            duck_type = sqlite_type_to_duckdb(stype)
            nn = " NOT NULL" if (tbl_snap.column_notnull.get(cname) or (can_enforce_pk and cname in pk_set)) else ""
            col_defs.append(f"{_quote_ident(cname)} {duck_type}{nn}")
        if can_enforce_pk:
            pk_cols = ", ".join(_quote_ident(c) for c in tbl_snap.primary_key)
            col_defs.append(f"PRIMARY KEY ({pk_cols})")
        return f"CREATE TABLE {qt} ({', '.join(col_defs)})"

    def initialize(self) -> None:
        """Create metadata table if missing (idempotent)."""
        with self.connect(read_only=False) as conn:
            self._create_metadata_table(conn, self.METADATA_TABLE)

    def import_sqlite_database(
        self,
        sqlite_path: str | Path,
        project_root: str | Path | None = None,
    ) -> dict[str, Any]:
        """Atomically and repeatably import read-only SQLite tables into DuckDB preserving types and PKs."""
        source = Path(sqlite_path)
        snapshot = read_sqlite_source_snapshot(source, project_root=project_root)
        imported_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        with self.connect(read_only=False) as conn:
            self._ensure_sqlite_extension(conn)
            escaped_path = source.resolve().as_posix().replace("'", "''")
            conn.execute(f"ATTACH '{escaped_path}' AS src_sqlite (TYPE SQLITE, READ_ONLY)")
            try:
                conn.execute("BEGIN TRANSACTION")
                try:
                    self._create_metadata_table(conn, self.METADATA_TABLE)
                    # Clean up tables previously imported from this source path if removed in updated SQLite
                    prev_rows = conn.execute(
                        f"SELECT table_name FROM {_quote_ident(self.METADATA_TABLE)} WHERE source_db_path = ?",
                        [snapshot.source_relative_path],
                    ).fetchall()
                    for (old_tbl,) in prev_rows:
                        if old_tbl not in snapshot.tables:
                            conn.execute(f"DROP TABLE IF EXISTS {_quote_ident(old_tbl)}")
                    # Remove stale rows for this source snapshot only; preserve unrelated tables/metadata
                    conn.execute(
                        f"DELETE FROM {_quote_ident(self.METADATA_TABLE)} WHERE source_db_path = ?",
                        [snapshot.source_relative_path],
                    )
                    for tname, tbl_snap in snapshot.tables.items():
                        qt = _quote_ident(tname)
                        conn.execute(f"DROP TABLE IF EXISTS {qt}")
                        conn.execute(self._build_create_table_sql(tbl_snap))
                        conn.execute(f"INSERT INTO {qt} SELECT * FROM src_sqlite.{qt}")
                        conn.execute(
                            f"INSERT OR REPLACE INTO {_quote_ident(self.METADATA_TABLE)} VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                tname,
                                snapshot.source_relative_path,
                                snapshot.source_sha256,
                                ",".join(tbl_snap.primary_key),
                                tbl_snap.row_count,
                                imported_at,
                            ],
                        )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                try:
                    conn.execute("DETACH src_sqlite")
                except Exception:
                    pass

        return {
            "source_relative_path": snapshot.source_relative_path,
            "source_sha256": snapshot.source_sha256,
            "imported_at_utc": imported_at,
            "table_count": len(snapshot.tables),
            "tables": {k: v.row_count for k, v in snapshot.tables.items()},
        }

    def list_tables(self) -> list[str]:
        """Return user table names stored in DuckDB (excluding internal metadata)."""
        with self.connect(read_only=True) as conn:
            rows = conn.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'main' AND table_name != ?
                ORDER BY table_name
                """,
                [self.METADATA_TABLE],
            ).fetchall()
            return [r[0] for r in rows]

    def get_import_metadata(self) -> list[dict[str, Any]]:
        """Fetch recorded SQLite import metadata rows."""
        with self.connect(read_only=True) as conn:
            cur = conn.execute(f"SELECT * FROM {_quote_ident(self.METADATA_TABLE)} ORDER BY table_name")
            cols = [d[0] for d in cur.description]
            return [serialize_record(dict(zip(cols, r))) for r in cur.fetchall()]

    def fetch_rows(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        """Execute a read-only analytical query and return serialized row dictionaries."""
        with self.connect(read_only=True) as conn:
            cur = conn.execute(sql, params or [])
            cols = [d[0] for d in cur.description]
            return [serialize_record(dict(zip(cols, r))) for r in cur.fetchall()]

    def verify_sqlite_parity(self, sqlite_path: str | Path) -> dict[str, Any]:
        """Verify table existence, row counts, PK values, nulls, duplicates, types, metadata, and samples."""
        source = Path(sqlite_path)
        snapshot = read_sqlite_source_snapshot(source)
        duck_tables = set(self.list_tables())
        mismatches: list[str] = []
        per_table: dict[str, dict[str, Any]] = {}

        metadata_rows = {row["table_name"]: row for row in self.get_import_metadata()}

        with self.connect(read_only=True) as conn:
            self._ensure_sqlite_extension(conn)
            escaped_path = source.resolve().as_posix().replace("'", "''")
            conn.execute(f"ATTACH '{escaped_path}' AS src_sqlite (TYPE SQLITE, READ_ONLY)")
            try:
                for tname, snap in snapshot.tables.items():
                    if tname not in duck_tables:
                        mismatches.append(f"Missing table in DuckDB: {tname}")
                        per_table[tname] = {"exists": False}
                        continue
                    qt = _quote_ident(tname)
                    duck_rows = int(conn.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0])
                    if duck_rows != snap.row_count:
                        mismatches.append(f"{tname}: row_count sqlite={snap.row_count} duckdb={duck_rows}")

                    meta = metadata_rows.get(tname)
                    meta_ok = bool(
                        meta
                        and meta.get("row_count") == snap.row_count
                        and meta.get("source_db_sha256") == snapshot.source_sha256
                    )
                    if not meta_ok:
                        mismatches.append(f"{tname}: import metadata mismatch or missing")

                    duck_nulls: dict[str, int] = {}
                    duck_types: dict[str, str] = {}
                    duck_pk_cols: list[str] = []
                    for desc_row in conn.execute(f"DESCRIBE {qt}").fetchall():
                        col, dtype, _, key_flag = desc_row[0], desc_row[1], desc_row[2], desc_row[3]
                        qc = _quote_ident(col)
                        duck_types[col] = dtype
                        if key_flag == "PRI":
                            duck_pk_cols.append(col)
                        expected_duck_type = sqlite_type_to_duckdb(snap.column_types.get(col, "TEXT"))
                        if dtype != expected_duck_type:
                            mismatches.append(
                                f"{tname}.{col}: type expected={expected_duck_type} actual={dtype}"
                            )
                        duck_nulls[col] = int(
                            conn.execute(f"SELECT COUNT(*) FROM {qt} WHERE {qc} IS NULL").fetchone()[0]
                        )
                        if duck_nulls[col] != snap.null_counts.get(col):
                            mismatches.append(
                                f"{tname}.{col}: null_count sqlite={snap.null_counts.get(col)} duckdb={duck_nulls[col]}"
                            )

                    duck_dup_pk = 0
                    pk_values_match = True
                    if snap.primary_key:
                        pk_expr = ", ".join(_quote_ident(c) for c in snap.primary_key)
                        distinct_pk = int(
                            conn.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {pk_expr} FROM {qt})").fetchone()[0]
                        )
                        duck_dup_pk = duck_rows - distinct_pk
                        if duck_dup_pk != snap.duplicate_pk_count:
                            mismatches.append(
                                f"{tname}: duplicate_pk sqlite={snap.duplicate_pk_count} duckdb={duck_dup_pk}"
                            )
                        diff_cnt = int(
                            conn.execute(
                                f"SELECT COUNT(*) FROM ("
                                f"(SELECT {pk_expr} FROM src_sqlite.{qt} EXCEPT SELECT {pk_expr} FROM {qt}) "
                                f"UNION ALL "
                                f"(SELECT {pk_expr} FROM {qt} EXCEPT SELECT {pk_expr} FROM src_sqlite.{qt})"
                                f")"
                            ).fetchone()[0]
                        )
                        pk_values_match = diff_cnt == 0
                        if not pk_values_match:
                            mismatches.append(f"{tname}: primary key value set mismatch count={diff_cnt}")

                    sample_match = True
                    for label, expected_row, order_suffix in (
                        ("first", snap.sample_first_row, ""),
                        ("last", snap.sample_last_row, " DESC"),
                    ):
                        if expected_row is not None:
                            order_clause = (
                                " ORDER BY " + ", ".join(f"{_quote_ident(c)}{order_suffix}" for c in snap.primary_key)
                                if snap.primary_key
                                else ""
                            )
                            cur = conn.execute(f"SELECT * FROM {qt}{order_clause} LIMIT 1")
                            cols = [d[0] for d in cur.description]
                            row = cur.fetchone()
                            duck_sample = serialize_record(dict(zip(cols, row))) if row else None
                            if duck_sample != expected_row:
                                sample_match = False
                                mismatches.append(f"{tname}: representative {label} row mismatch")

                    per_table[tname] = {
                        "exists": True,
                        "row_count": duck_rows,
                        "row_count_match": duck_rows == snap.row_count,
                        "null_counts_match": duck_nulls == snap.null_counts,
                        "duplicate_pk_match": duck_dup_pk == snap.duplicate_pk_count,
                        "pk_values_match": pk_values_match,
                        "pk_constraint_preserved": set(duck_pk_cols) == set(snap.primary_key),
                        "metadata_match": meta_ok,
                        "sample_row_match": sample_match,
                        "duckdb_types": duck_types,
                    }
            finally:
                try:
                    conn.execute("DETACH src_sqlite")
                except Exception:
                    pass

        return {
            "passed": len(mismatches) == 0,
            "mismatches": mismatches,
            "table_count_verified": len(snapshot.tables),
            "tables": per_table,
        }

    def verify_full_cell_parity(self, sqlite_path: str | Path) -> dict[str, Any]:
        """Compare every cell value across every row and column of all SQLite tables."""
        source = Path(sqlite_path)
        if not source.exists():
            raise FileNotFoundError(f"SQLite source database not found: {source}")

        sconn = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
        mismatches: list[str] = []
        table_cells: dict[str, dict[str, int]] = {}
        try:
            tables = [
                r[0]
                for r in sconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            duck_tables = set(self.list_tables())
            with self.connect(read_only=True) as dconn:
                for tname in tables:
                    qt = _quote_ident(tname)
                    pragma = sconn.execute(f"PRAGMA table_info({qt})").fetchall()
                    cols_cnt = len(pragma)
                    if tname not in duck_tables:
                        s_cnt = int(sconn.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0])
                        mismatches.append(f"Missing table in DuckDB: {tname}")
                        table_cells[tname] = {"rows": s_cnt, "columns": cols_cnt, "cells": s_cnt * cols_cnt}
                        continue
                    pk_cols = [c[1] for c in sorted((c for c in pragma if c[5] > 0), key=lambda x: x[5])]
                    order_cols = pk_cols if pk_cols else [c[1] for c in pragma]
                    order_sql = (
                        " ORDER BY " + ", ".join(f"{_quote_ident(c)} NULLS LAST" for c in order_cols)
                        if order_cols
                        else ""
                    )
                    s_rows = sconn.execute(f"SELECT * FROM {qt}{order_sql}").fetchall()
                    d_rows = dconn.execute(f"SELECT * FROM {qt}{order_sql}").fetchall()
                    if len(s_rows) != len(d_rows):
                        mismatches.append(f"{tname}: row_count sqlite={len(s_rows)} duckdb={len(d_rows)}")
                    elif s_rows != d_rows:
                        mismatches.append(f"{tname}: full-cell value mismatch detected")
                    table_cells[tname] = {"rows": len(s_rows), "columns": cols_cnt, "cells": len(s_rows) * cols_cnt}
        finally:
            sconn.close()

        return {
            "passed": len(mismatches) == 0,
            "mismatches": mismatches,
            "tables": table_cells,
        }
