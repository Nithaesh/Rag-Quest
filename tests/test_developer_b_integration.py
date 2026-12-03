"""Offline regression tests for Developer B ToolRegistry integration (using tmp_path fixtures)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from apps.api.routes.investigate import _map_report_for_frontend
from core.agents.tool_registry import create_default_registry, create_integrated_registry
from core.structured.duckdb_store import DuckDBStore


def _build_temp_structured_dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a minimal synthetic SQLite/DuckDB + log fixture in tmp_path."""
    dataset_dir = tmp_path / "mwi_dataset"
    logs_dir = dataset_dir / "logs"
    store_dir = tmp_path / "store"
    logs_dir.mkdir(parents=True, exist_ok=True)
    store_dir.mkdir(parents=True, exist_ok=True)

    sqlite_path = dataset_dir / "mwi.sqlite"
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            """
            CREATE TABLE creators (
                creator_id TEXT PRIMARY KEY,
                handle TEXT NOT NULL,
                tier TEXT NOT NULL,
                kyc_status TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE payouts (
                payout_id TEXT PRIMARY KEY,
                creator_id TEXT NOT NULL,
                net_inr REAL NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO creators (creator_id, handle, tier, kyc_status) VALUES (?, ?, ?, ?)",
            ("CR-101", "@test_creator", "gold", "verified"),
        )
        conn.execute(
            "INSERT INTO payouts (payout_id, creator_id, net_inr, status, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("PAY-501", "CR-101", 42000.0, "held", "2026-08-14T10:00:00Z"),
        )
        conn.commit()

    duckdb_path = store_dir / "mwi.duckdb"
    store = DuckDBStore(duckdb_path)
    store.import_sqlite_database(sqlite_path)

    log_file = logs_dir / "payout_audit.jsonl"
    log_file.write_text(
        json.dumps(
            {
                "timestamp": "2026-08-14T10:05:00Z",
                "actor": "emp_ops_1",
                "creator_id": "CR-101",
                "resource": "PAY-501",
                "status": "HELD",
                "message": "Payout PAY-501 held for KYC verification.",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("MWI_DATASET_DIR", str(dataset_dir))
    monkeypatch.setenv("MWI_STORE_DIR", str(store_dir))
    monkeypatch.setenv("MWI_DUCKDB_PATH", str(duckdb_path))
    monkeypatch.setenv("MWI_SQLITE_PATH", str(sqlite_path))
    monkeypatch.setenv("MWI_LOGS_DIR", str(logs_dir))
    monkeypatch.setenv("MWI_EMAILS_DIR", str(dataset_dir / "emails"))
    monkeypatch.setenv("MWI_SLACK_DIR", str(dataset_dir / "slack"))
    return duckdb_path


def test_integrated_registry_exposes_all_ten_real_tools() -> None:
    default_real = create_default_registry(mode="real", load_env=False)
    assert default_real.get("query_sql").real_fn is None

    integrated = create_integrated_registry(mode="real", load_env=False)
    names = {t.name for t in integrated.list_tools(available_only=True)}
    assert names == {
        "search_documents",
        "search_comms",
        "get_source_catalog",
        "query_sql",
        "run_validated_sql",
        "search_logs",
        "resolve_entity",
        "build_timeline",
        "get_schema_cards",
        "verify_claims",
    }


def test_real_mode_never_falls_back_to_mocks_when_dataset_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MWI_DATASET_DIR", str(tmp_path / "missing_dataset"))
    monkeypatch.setenv("MWI_STORE_DIR", str(tmp_path / "missing_store"))
    monkeypatch.delenv("MWI_DUCKDB_PATH", raising=False)
    monkeypatch.delenv("MWI_LOGS_DIR", raising=False)
    monkeypatch.delenv("MWI_EMAILS_DIR", raising=False)
    monkeypatch.delenv("MWI_SLACK_DIR", raising=False)

    registry = create_integrated_registry(mode="real", load_env=False)

    for tool_name, args in (
        ("get_schema_cards", {}),
        ("query_sql", {"question": "total payouts"}),
        ("run_validated_sql", {"sql": "SELECT payout_id FROM payouts LIMIT 5"}),
        ("search_logs", {"query": "PAY-501"}),
        ("resolve_entity", {"name_or_id": "CR-101"}),
        ("build_timeline", {"entity_ids": ["CR-101"]}),
    ):
        res = registry.execute(tool_name, args, raise_on_error=False)
        assert res.success is False
        assert res.error
        assert res.metadata.get("simulated") is False


def test_developer_b_real_tools_end_to_end_on_temp_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _build_temp_structured_dataset(tmp_path, monkeypatch)
    registry = create_integrated_registry(mode="real", load_env=False)

    cards_res = registry.execute("get_schema_cards", {})
    assert cards_res.success is True
    assert len(cards_res.data["schema_cards"]) == 2

    sql_res = registry.execute(
        "run_validated_sql",
        {"sql": "SELECT payout_id, creator_id, net_inr FROM payouts LIMIT 10"},
    )
    assert sql_res.success is True
    assert sql_res.evidence
    assert sql_res.evidence[0].source_type == "sql"
    assert "[SQL:" in sql_res.evidence[0].citation

    nl_res = registry.execute("query_sql", {"question": "Show payouts for CR-101", "max_rows": 10})
    assert nl_res.success is True
    assert nl_res.metadata.get("simulated") is False

    logs_res = registry.execute("search_logs", {"query": "PAY-501", "limit": 10})
    assert logs_res.success is True
    assert logs_res.evidence
    assert logs_res.evidence[0].source_type == "log"
    assert "[LOG:" in logs_res.evidence[0].citation

    ent_res = registry.execute("resolve_entity", {"name_or_id": "CR-101"})
    assert ent_res.success is True
    assert ent_res.data["entity"]["entity_id"] == "CR-101"

    tl_res = registry.execute("build_timeline", {"entity_ids": ["CR-101"]})
    assert tl_res.success is True
    assert tl_res.evidence

    verify_res = registry.execute(
        "verify_claims",
        {
            "claims": [
                {"text": "Payout PAY-501 exists", "locators": [sql_res.evidence[0].citation]}
            ],
            "store": None,
        },
    )
    assert verify_res.success is True
    status = verify_res.data["verified_claims"][0]["locator_verification_status"]
    assert status == "all_locators_verified"


def test_map_report_for_frontend_populates_timeline_from_evidence() -> None:
    mapped = _map_report_for_frontend(
        {
            "objective": "Test",
            "executive_summary": "Summary",
            "evidence": [
                {
                    "evidence_id": "e2",
                    "source_type": "log",
                    "source_id": "[LOG: a.log:2]",
                    "citation": "[LOG: a.log:2]",
                    "text": "Second event",
                    "timestamp": "2026-08-14T10:05:00Z",
                },
                {
                    "evidence_id": "e1",
                    "source_type": "sql",
                    "source_id": "[SQL: payouts:PAY-501]",
                    "citation": "[SQL: payouts:PAY-501]",
                    "text": "First event",
                    "timestamp": "2026-08-14T10:00:00Z",
                },
            ],
        }
    )
    assert len(mapped["timeline"]) == 2
    assert mapped["timeline"][0]["ts"] == "2026-08-14 10:00 UTC"
    assert "First event" in mapped["timeline"][0]["event"]
