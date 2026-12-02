"""Adapters connecting Developer B's structured, entity, and evidence tools to ToolRegistry."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from core.agents.tool_models import Evidence, ToolResult
from core.evidence.verify import verify_structured_claims
from core.structured.duckdb_store import DuckDBStore
from core.structured.tools import (
    build_timeline as b_build_timeline,
)
from core.structured.tools import (
    get_schema_cards as b_get_schema_cards,
)
from core.structured.tools import (
    query_sql as b_query_sql,
)
from core.structured.tools import (
    resolve_entity as b_resolve_entity,
)
from core.structured.tools import (
    run_validated_sql as b_run_validated_sql,
)
from core.structured.tools import (
    search_logs as b_search_logs,
)


def _resolve_paths() -> dict[str, Path | None]:
    """Resolve Developer B dataset and DuckDB store paths from environment or defaults."""
    dataset_root = Path(os.getenv("MWI_DATASET_DIR", "data/raw/mwi_dataset"))
    store_dir = Path(os.getenv("MWI_STORE_DIR", "data/store"))

    explicit_duckdb = os.getenv("MWI_DUCKDB_PATH")
    duckdb_path: Path | None = (
        Path(explicit_duckdb) if explicit_duckdb else store_dir / "mwi.duckdb"
    )
    if duckdb_path is not None and not duckdb_path.exists() and store_dir.is_dir():
        candidates = sorted(store_dir.glob("*.duckdb"))
        if candidates:
            duckdb_path = candidates[0]

    logs_dir = Path(os.getenv("MWI_LOGS_DIR", str(dataset_root / "logs")))
    emails_dir = Path(os.getenv("MWI_EMAILS_DIR", str(dataset_root / "emails")))
    slack_dir = Path(os.getenv("MWI_SLACK_DIR", str(dataset_root / "slack")))

    sqlite_path: Path | None = None
    explicit_sqlite = os.getenv("MWI_SQLITE_PATH")
    if explicit_sqlite:
        sqlite_path = Path(explicit_sqlite)
    elif dataset_root.is_dir():
        for ext in ("*.sqlite", "*.sqlite3", "*.db"):
            found = sorted(dataset_root.glob(ext))
            if found:
                sqlite_path = found[0]
                break

    return {
        "dataset_root": dataset_root,
        "store_dir": store_dir,
        "duckdb_path": duckdb_path,
        "logs_dir": logs_dir,
        "emails_dir": emails_dir,
        "slack_dir": slack_dir,
        "sqlite_path": sqlite_path,
    }


def _infer_source_type(ref: str, default: str) -> str:
    upper = ref.upper()
    if upper.startswith("[SQL:") or upper.startswith("SQL:"):
        return "sql"
    if upper.startswith("[LOG:") or upper.startswith("LOG:"):
        return "log"
    if upper.startswith("[EMAIL:") or upper.startswith("EMAIL:"):
        return "email"
    if upper.startswith("[SLACK:") or upper.startswith("SLACK:"):
        return "slack"
    return default


def _evidence_from_refs(
    refs: Iterable[str],
    *,
    tool_name: str,
    default_source_type: str,
    summary_text: str = "",
) -> list[Evidence]:
    items: list[Evidence] = []
    seen: set[str] = set()
    for idx, raw_ref in enumerate(refs, start=1):
        ref = str(raw_ref).strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        digest = hashlib.sha1(ref.encode("utf-8")).hexdigest()[:10]
        items.append(
            Evidence(
                evidence_id=f"{tool_name}-{idx}-{digest}",
                source_type=_infer_source_type(ref, default_source_type),
                source_id=ref,
                source_ref=ref,
                locator=ref,
                content=summary_text or f"Grounded record from {tool_name}: {ref}",
                citation=ref,
                metadata={"tool_name": tool_name, "simulated": False},
            )
        )
    return items


def _error_from_tool_response(resp: dict[str, Any]) -> str | None:
    err = resp.get("error")
    if not err:
        return None
    if isinstance(err, dict):
        code = err.get("code", "ERROR")
        msg = err.get("message", "Unknown error")
        return f"{code}: {msg}"
    return str(err)


def _tool_response_to_result(
    resp: dict[str, Any],
    *,
    tool_name: str,
    default_source_type: str,
    evidence_override: list[Evidence] | None = None,
    data_override: Any | None = None,
) -> ToolResult:
    success = bool(resp.get("success", False))
    error = None if success else _error_from_tool_response(resp)
    refs = resp.get("source_references") or []
    evidence = (
        evidence_override
        if evidence_override is not None
        else _evidence_from_refs(refs, tool_name=tool_name, default_source_type=default_source_type)
    )
    metadata = {
        "simulated": False,
        "query_metadata": resp.get("query_metadata") or {},
        "truncation": resp.get("truncation") or {},
        "execution_metadata": resp.get("execution_metadata") or {},
        "provenance": resp.get("provenance") or {},
    }
    return ToolResult(
        success=success,
        tool_name=tool_name,
        data=data_override if data_override is not None else (resp.get("data") or {}),
        evidence=evidence,
        error=error,
        metadata=metadata,
    )


def _require_duckdb_store(
    paths: dict[str, Path | None], tool_name: str
) -> tuple[DuckDBStore | None, ToolResult | None]:
    duckdb_path = paths["duckdb_path"]
    if duckdb_path is None or not duckdb_path.exists():
        return None, ToolResult(
            success=False,
            tool_name=tool_name,
            data={"duckdb_path": str(duckdb_path) if duckdb_path else None},
            evidence=[],
            error=(
                f"DuckDB store not found at '{duckdb_path}'. "
                "Ingest the structured dataset before running SQL tools in real mode."
            ),
            metadata={"simulated": False},
        )
    return DuckDBStore(duckdb_path), None


def real_query_sql(question: str, max_rows: int = 200) -> ToolResult:
    """Real adapter for Developer B's ``query_sql``."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "query_sql")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp = b_query_sql(
        store,
        question,
        max_rows=max_rows,
        sqlite_path=paths["sqlite_path"],
    )
    data = resp.get("data")
    if isinstance(data, list):
        data = {"question": question, "rows": data}
    elif isinstance(data, dict):
        data = {"question": question, **data}
    return _tool_response_to_result(
        resp,
        tool_name="query_sql",
        default_source_type="sql",
        data_override=data,
    )


def real_run_validated_sql(sql: str) -> ToolResult:
    """Real adapter for Developer B's ``run_validated_sql``."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "run_validated_sql")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp = b_run_validated_sql(
        store,
        sql,
        sqlite_path=paths["sqlite_path"],
    )
    data = resp.get("data")
    if isinstance(data, list):
        data = {"sql": sql, "rows": data}
    elif isinstance(data, dict):
        data = {"sql": sql, **data}
    return _tool_response_to_result(
        resp,
        tool_name="run_validated_sql",
        default_source_type="sql",
        data_override=data,
    )


def real_search_logs(
    query: str,
    filters: dict[str, Any] | None = None,
    limit: int = 50,
) -> ToolResult:
    """Real adapter for Developer B's ``search_logs``."""
    paths = _resolve_paths()
    logs_dir = paths["logs_dir"]
    if logs_dir is None or not logs_dir.is_dir():
        return ToolResult(
            success=False,
            tool_name="search_logs",
            data={"logs_dir": str(logs_dir) if logs_dir else None},
            evidence=[],
            error=f"Logs directory not found at '{logs_dir}'.",
            metadata={"simulated": False},
        )

    f = filters or {}
    resp = b_search_logs(
        logs_dir,
        query_text=query,
        log_files=f.get("log_files"),
        start_utc=f.get("start_utc"),
        end_utc=f.get("end_utc"),
        actor=f.get("actor"),
        creator_id=f.get("creator_id"),
        resource=f.get("resource"),
        status=f.get("status"),
        tag=f.get("tag"),
        limit=limit,
        offset=int(f.get("offset", 0)),
        dataset_root=_optional_dir(paths["dataset_root"]),
    )

    evidence: list[Evidence] = []
    raw_data = resp.get("data")
    if isinstance(raw_data, dict):
        records = raw_data.get("records", [])
    elif isinstance(raw_data, list):
        records = raw_data
    else:
        records = []
    for idx, rec in enumerate(records, start=1):
        if not isinstance(rec, dict):
            continue
        loc = str(rec.get("locator") or f"[LOG: record:{idx}]")
        msg = str(rec.get("raw_line") or rec.get("message") or rec)
        digest = hashlib.sha1(loc.encode("utf-8")).hexdigest()[:10]
        evidence.append(
            Evidence(
                evidence_id=f"search_logs-{idx}-{digest}",
                source_type="log",
                source_id=loc,
                source_ref=loc,
                locator=loc,
                content=msg,
                citation=loc,
                timestamp=rec.get("timestamp_utc"),
                metadata={"tool_name": "search_logs", "simulated": False},
            )
        )
    if not evidence and resp.get("source_references"):
        evidence = _evidence_from_refs(
            resp["source_references"],
            tool_name="search_logs",
            default_source_type="log",
        )

    return _tool_response_to_result(
        resp,
        tool_name="search_logs",
        default_source_type="log",
        evidence_override=evidence,
    )


def _optional_dir(path: Path | None) -> Path | None:
    return path if path is not None and path.is_dir() else None


def real_resolve_entity(name_or_id: str) -> ToolResult:
    """Real adapter for Developer B's ``resolve_entity``."""
    paths = _resolve_paths()
    duckdb_path = paths["duckdb_path"]
    store = DuckDBStore(duckdb_path) if duckdb_path is not None and duckdb_path.exists() else None
    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    if store is None and logs_dir is None and emails_dir is None and slack_dir is None:
        return ToolResult(
            success=False,
            tool_name="resolve_entity",
            data={"name_or_id": name_or_id},
            evidence=[],
            error="No DuckDB store, logs, emails, or slack directories found on disk.",
            metadata={"simulated": False},
        )

    resp = b_resolve_entity(
        name_or_id,
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )
    raw_data = resp.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else {"result": raw_data}
    # Expose normalized 'entity' dict expected by qa_nodes.execute_tools
    if data.get("resolved_entity_id") and "entity" not in data:
        data["entity"] = {
            "entity_id": data["resolved_entity_id"],
            "canonical_name": data.get("canonical_name") or name_or_id,
            "entity_type": data.get("entity_type") or "unknown",
        }
    return _tool_response_to_result(
        resp,
        tool_name="resolve_entity",
        default_source_type="entity",
        data_override=data,
    )


def real_build_timeline(
    entity_ids: list[str],
    start: str | None = None,
    end: str | None = None,
) -> ToolResult:
    """Real adapter for Developer B's ``build_timeline``."""
    paths = _resolve_paths()
    duckdb_path = paths["duckdb_path"]
    store = DuckDBStore(duckdb_path) if duckdb_path is not None and duckdb_path.exists() else None
    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    if store is None and logs_dir is None and emails_dir is None and slack_dir is None:
        return ToolResult(
            success=False,
            tool_name="build_timeline",
            data={"entity_ids": entity_ids},
            evidence=[],
            error="No DuckDB store, logs, emails, or slack directories found on disk.",
            metadata={"simulated": False},
        )

    resp = b_build_timeline(
        entity_ids,
        start=start,
        end=end,
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )

    evidence: list[Evidence] = []
    raw_data = resp.get("data")
    events = raw_data.get("events", []) if isinstance(raw_data, dict) else []
    for idx, ev in enumerate(events, start=1):
        if not isinstance(ev, dict):
            continue
        loc = str(ev.get("source_ref") or ev.get("locator") or f"[TIMELINE:{idx}]")
        summary = str(ev.get("summary") or ev.get("description") or ev)
        digest = hashlib.sha1(f"{idx}:{loc}".encode()).hexdigest()[:10]
        evidence.append(
            Evidence(
                evidence_id=f"build_timeline-{idx}-{digest}",
                source_type=_infer_source_type(loc, str(ev.get("source_type") or "timeline")),
                source_id=loc,
                source_ref=loc,
                locator=loc,
                content=summary,
                citation=loc,
                timestamp=ev.get("timestamp_utc") or ev.get("timestamp"),
                metadata={"tool_name": "build_timeline", "simulated": False},
            )
        )
    if not evidence and resp.get("source_references"):
        evidence = _evidence_from_refs(
            resp["source_references"],
            tool_name="build_timeline",
            default_source_type="timeline",
        )

    return _tool_response_to_result(
        resp,
        tool_name="build_timeline",
        default_source_type="timeline",
        evidence_override=evidence,
    )


def real_get_schema_cards() -> ToolResult:
    """Real adapter for Developer B's ``get_schema_cards``."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "get_schema_cards")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp = b_get_schema_cards(store, sqlite_path=paths["sqlite_path"])
    cards = resp.get("data") or []
    return _tool_response_to_result(
        resp,
        tool_name="get_schema_cards",
        default_source_type="sql",
        data_override={"schema_cards": cards},
    )


def real_verify_claims(claims: list[Any], store: Any = None) -> ToolResult:
    """Real adapter for Developer B's ``verify_structured_claims``."""
    paths = _resolve_paths()
    duckdb_store = store if isinstance(store, DuckDBStore) else None
    if duckdb_store is None:
        duckdb_path = paths["duckdb_path"]
        if duckdb_path is not None and duckdb_path.exists():
            duckdb_store = DuckDBStore(duckdb_path)

    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    verification = verify_structured_claims(
        claims,
        store=duckdb_store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )
    return ToolResult(
        success=True,
        tool_name="verify_claims",
        data={
            "verified_claims": verification.get("claim_checks", []),
            "total_claims": verification.get("total_claims", 0),
            "store_provided": store is not None or duckdb_store is not None,
        },
        evidence=[],
        metadata={"simulated": False},
    )
