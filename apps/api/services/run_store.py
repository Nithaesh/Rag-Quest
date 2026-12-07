"""SQLite-backed persistent store for investigation/chat runs and user feedback."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class PersistentRunStore:
    """Thread-safe SQLite store keeping the last ``retention_limit`` runs."""

    def __init__(self, db_path: Path, *, retention_limit: int = 200) -> None:
        self._db_path = db_path
        self._retention_limit = max(10, retention_limit)
        self._lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'investigation',
                    question TEXT NOT NULL,
                    depth INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'accepted',
                    stage TEXT NOT NULL DEFAULT 'queued',
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    degraded INTEGER NOT NULL DEFAULT 0,
                    error_detail TEXT,
                    sources_touched_json TEXT NOT NULL DEFAULT '[]',
                    trace_json TEXT NOT NULL DEFAULT '[]',
                    report_json TEXT,
                    debug_trace_json TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    rating TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def mark_interrupted_runs_failed(self) -> int:
        """Mark any runs left in active states from a prior process as failed."""
        now = datetime.now(UTC).isoformat()
        msg = "Server restarted while run was in progress."
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET status = 'failed',
                    stage = 'failed',
                    finished_at = ?,
                    error_detail = COALESCE(NULLIF(error_detail, ''), ?)
                WHERE status IN ('accepted', 'queued', 'running')
                """,
                (now, msg),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def upsert_run(
        self,
        *,
        run_id: str,
        kind: str = "investigation",
        question: str,
        depth: int = 3,
        status: str = "accepted",
        stage: str = "queued",
        started_at: str | None = None,
        finished_at: str | None = None,
        degraded: bool = False,
        error_detail: str | None = None,
        sources_touched: list[str] | None = None,
        trace_events: list[dict[str, Any]] | None = None,
        report: dict[str, Any] | None = None,
        debug_trace: dict[str, Any] | None = None,
    ) -> None:
        now = started_at or datetime.now(UTC).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, kind, question, depth, status, stage,
                    started_at, finished_at, degraded, error_detail,
                    sources_touched_json, trace_json, report_json, debug_trace_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = excluded.status,
                    stage = excluded.stage,
                    finished_at = COALESCE(excluded.finished_at, runs.finished_at),
                    degraded = excluded.degraded,
                    error_detail = COALESCE(excluded.error_detail, runs.error_detail),
                    sources_touched_json = excluded.sources_touched_json,
                    trace_json = excluded.trace_json,
                    report_json = COALESCE(excluded.report_json, runs.report_json),
                    debug_trace_json = COALESCE(excluded.debug_trace_json, runs.debug_trace_json)
                """,
                (
                    run_id,
                    kind,
                    question,
                    depth,
                    status,
                    stage,
                    now,
                    finished_at,
                    1 if degraded else 0,
                    error_detail,
                    json.dumps(sources_touched or [], ensure_ascii=False),
                    json.dumps(trace_events or [], ensure_ascii=False, default=str),
                    json.dumps(report, ensure_ascii=False, default=str) if report is not None else None,
                    json.dumps(debug_trace, ensure_ascii=False, default=str) if debug_trace is not None else None,
                ),
            )
            conn.execute(
                """
                DELETE FROM runs
                WHERE run_id NOT IN (
                    SELECT run_id FROM runs ORDER BY started_at DESC LIMIT ?
                )
                """,
                (self._retention_limit,),
            )
            conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_dict(row)

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, self._retention_limit))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, kind, question, depth, status, stage,
                       started_at, finished_at, degraded, error_detail, sources_touched_json
                FROM runs
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                out.append(
                    {
                        "run_id": row["run_id"],
                        "kind": row["kind"],
                        "question": row["question"],
                        "depth": int(row["depth"]),
                        "status": row["status"],
                        "stage": row["stage"],
                        "started_at": row["started_at"],
                        "finished_at": row["finished_at"],
                        "degraded": bool(row["degraded"]),
                        "error_detail": row["error_detail"],
                        "sources_touched": json.loads(row["sources_touched_json"] or "[]"),
                    }
                )
            return out

    def delete_run(self, run_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
            conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    def add_feedback(self, *, run_id: str, rating: str, note: str = "") -> int:
        now = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO feedback (run_id, rating, note, created_at) VALUES (?, ?, ?, ?)",
                (run_id, rating, note[:1000], now),
            )
            conn.commit()
            return int(cur.lastrowid or 0)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "kind": row["kind"],
            "question": row["question"],
            "depth": int(row["depth"]),
            "status": row["status"],
            "stage": row["stage"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "degraded": bool(row["degraded"]),
            "error": row["error_detail"],
            "sources_touched": json.loads(row["sources_touched_json"] or "[]"),
            "trace_events": json.loads(row["trace_json"] or "[]"),
            "report": json.loads(row["report_json"]) if row["report_json"] else None,
            "debug_trace": json.loads(row["debug_trace_json"]) if row["debug_trace_json"] else None,
        }
