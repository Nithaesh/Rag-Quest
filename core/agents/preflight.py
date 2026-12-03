"""Startup and runtime preflight checks for real-mode data stores and LLM readiness."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from core.agents.developer_b_adapters import _resolve_paths


class ComponentStatus(BaseModel):
    """Readiness status for a single backend dependency."""

    ready: bool
    path: str | None = None
    detail: str = ""


class ReadinessReport(BaseModel):
    """Aggregate preflight status returned by ``check_readiness()`` and readiness endpoint."""

    tool_mode: str = "real"
    data_ready: bool = False
    llm_ready: bool = False
    ready: bool = False
    degraded: bool = False
    llm_roles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    chunk_counts: dict[str, int] = Field(default_factory=dict)
    missing_files: list[str] = Field(default_factory=list)
    components: dict[str, ComponentStatus] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _check_qdrant(qdrant_dir: Path, collection_name: str = "chunks") -> ComponentStatus:
    if not qdrant_dir.is_dir():
        return ComponentStatus(
            ready=False,
            path=str(qdrant_dir),
            detail=f"Qdrant directory missing: {qdrant_dir}",
        )
    col_dir = qdrant_dir / "collection" / collection_name
    if not col_dir.exists():
        return ComponentStatus(
            ready=False,
            path=str(qdrant_dir),
            detail=f"Qdrant collection '{collection_name}' missing in {qdrant_dir}",
        )
    has_files = any(col_dir.rglob("*"))
    if not has_files:
        return ComponentStatus(
            ready=False,
            path=str(col_dir),
            detail=f"Qdrant collection '{collection_name}' is empty.",
        )
    return ComponentStatus(ready=True, path=str(qdrant_dir), detail="Qdrant collection ready.")


def _check_fts5(fts_path: Path) -> ComponentStatus:
    if not fts_path.is_file():
        return ComponentStatus(
            ready=False,
            path=str(fts_path),
            detail=f"FTS5 SQLite store missing: {fts_path}",
        )
    try:
        with sqlite3.connect(f"file:{fts_path}?mode=ro", uri=True) as conn:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            if not tables:
                return ComponentStatus(
                    ready=False,
                    path=str(fts_path),
                    detail="FTS5 SQLite store has no tables.",
                )
    except Exception as exc:
        return ComponentStatus(
            ready=False,
            path=str(fts_path),
            detail=f"FTS5 SQLite unreadable: {exc}",
        )
    return ComponentStatus(ready=True, path=str(fts_path), detail="FTS5 index ready.")


def _expected_dataset_files() -> list[str]:
    """Extract expected dataset filenames from ``docs/data_dictionary.md``."""
    dd_path = Path(__file__).resolve().parents[2] / "docs" / "data_dictionary.md"
    if not dd_path.is_file():
        return []
    text = dd_path.read_text(encoding="utf-8")
    names = re.findall(
        r"`([A-Za-z0-9_./-]+\.(?:pdf|docx|md|txt|json|csv|log|db))`",
        text,
    )
    # Deduplicate by basename while preserving order
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in names:
        base = Path(raw).name
        if base not in seen:
            seen.add(base)
            ordered.append(base)
    return ordered


def _get_fts_chunk_counts(fts_path: Path) -> dict[str, int]:
    """Return per-source_type chunk counts from ``chunks_fts`` if readable."""
    if not fts_path.is_file():
        return {}
    try:
        with sqlite3.connect(f"file:{fts_path}?mode=ro", uri=True) as conn:
            rows = conn.execute(
                "SELECT UPPER(source_type), COUNT(*) FROM chunks_fts GROUP BY UPPER(source_type)"
            ).fetchall()
            return {str(st): int(cnt) for st, cnt in rows if st}
    except Exception:
        return {}


def check_readiness(
    *,
    tool_mode: str | None = None,
    load_env: bool = True,
) -> ReadinessReport:
    """Inspect DuckDB, SQLite, Qdrant, FTS5, logs directory, and LLM configuration."""
    if load_env:
        load_dotenv(override=False)

    resolved_mode = (tool_mode or os.getenv("TOOL_MODE", "real")).strip().lower()
    paths = _resolve_paths()
    store_dir = paths["store_dir"] or Path("data/store")

    duckdb_path = paths["duckdb_path"]
    duckdb_ok = duckdb_path is not None and duckdb_path.is_file()
    duckdb_status = ComponentStatus(
        ready=duckdb_ok,
        path=str(duckdb_path) if duckdb_path else None,
        detail="DuckDB store ready." if duckdb_ok else f"DuckDB file missing: {duckdb_path}",
    )

    sqlite_path = paths["sqlite_path"]
    sqlite_ok = sqlite_path is not None and sqlite_path.is_file()
    sqlite_status = ComponentStatus(
        ready=sqlite_ok,
        path=str(sqlite_path) if sqlite_path else None,
        detail="SQLite source ready." if sqlite_ok else "SQLite source file not found.",
    )

    qdrant_dir = Path(os.getenv("RETRIEVAL_QDRANT_PATH", str(store_dir / "qdrant")))
    qdrant_col = os.getenv("RETRIEVAL_QDRANT_COLLECTION", "chunks")
    qdrant_status = _check_qdrant(qdrant_dir, qdrant_col)

    fts_path = Path(os.getenv("RETRIEVAL_FTS_SQLITE_PATH", str(store_dir / "fts.sqlite")))
    fts_status = _check_fts5(fts_path)
    chunk_counts = _get_fts_chunk_counts(fts_path) if fts_status.ready else {}
    dataset_root = paths["dataset_root"]
    missing_files: list[str] = []
    zero_chunk_types: list[str] = []
    if dataset_root is not None and dataset_root.is_dir():
        present_names = {p.name for p in dataset_root.rglob("*") if p.is_file()}
        expected = _expected_dataset_files()
        # Only enforce full 44-file manifest when dataset_root is the real MWI dataset dir
        if expected and len(present_names) >= 10:
            missing_files = [name for name in expected if name not in present_names]
            if "emails.json" in missing_files:
                zero_chunk_types.append("EMAIL")

    if fts_status.ready and dataset_root is not None and dataset_root.is_dir():
        has_email_src = any(
            list(dataset_root.rglob("emails.json*")) + list(dataset_root.rglob("*.eml"))
        )
        has_slack_src = any(list(dataset_root.rglob("messages.json*")))
        has_doc_src = any(
            list(dataset_root.rglob("*.pdf"))
            + list(dataset_root.rglob("*.docx"))
            + list(dataset_root.rglob("*.md"))
            + list(dataset_root.rglob("*.txt"))
        )
        if has_email_src and chunk_counts.get("EMAIL", 0) == 0 and "EMAIL" not in zero_chunk_types:
            zero_chunk_types.append("EMAIL")
        if has_slack_src and chunk_counts.get("SLACK", 0) == 0:
            zero_chunk_types.append("SLACK")
        doc_total = sum(
            chunk_counts.get(k, 0) for k in ("DOC", "PDF", "DOCX", "MARKDOWN", "TEXT")
        )
        if has_doc_src and doc_total == 0:
            zero_chunk_types.append("DOC")
        if zero_chunk_types:
            fts_status = ComponentStatus(
                ready=False,
                path=str(fts_path),
                detail=f"Dataset source types missing or have zero chunks: {', '.join(zero_chunk_types)}",
            )

    logs_dir = paths["logs_dir"]
    logs_ok = logs_dir is not None and logs_dir.is_dir() and any(
        list(logs_dir.glob("*.log")) + list(logs_dir.glob("*audit*.json*"))
    )
    logs_status = ComponentStatus(
        ready=logs_ok,
        path=str(logs_dir) if logs_dir else None,
        detail="Logs directory ready." if logs_ok else f"No log files found in {logs_dir}",
    )

    ollama_enabled = (
        os.getenv("LLM_PRIMARY_PROVIDER", "").strip().lower() == "ollama"
        or os.getenv("LLM_OLLAMA_ENABLED", "").strip().lower() in ("1", "true", "yes")
        or os.getenv("OLLAMA_ENABLED", "").strip().lower() in ("1", "true", "yes")
    )
    has_gemini = bool((os.getenv("GEMINI_API_KEY") or "").strip())
    has_groq = bool((os.getenv("GROQ_API_KEY") or "").strip())
    llm_ok = ollama_enabled or has_gemini or has_groq
    llm_status = ComponentStatus(
        ready=llm_ok,
        path=None,
        detail=(
            "LLM provider configured."
            if llm_ok
            else (
                "No LLM provider configured "
                "(set GEMINI_API_KEY, GROQ_API_KEY, or OLLAMA_ENABLED=true)."
            )
        ),
    )

    components: dict[str, ComponentStatus] = {
        "duckdb": duckdb_status,
        "sqlite": sqlite_status,
        "qdrant": qdrant_status,
        "fts5": fts_status,
        "logs_dir": logs_status,
        "llm": llm_status,
    }
    data_components = ("duckdb", "sqlite", "qdrant", "fts5", "logs_dir")
    missing = [name for name in components if not components[name].ready]
    data_ready = all(components[name].ready for name in data_components)

    warnings: list[str] = []
    if resolved_mode == "mock":
        warnings.append("Simulated data, not an answer (TOOL_MODE=mock).")
    if not data_ready:
        missing_data = [name for name in data_components if not components[name].ready]
        warnings.append(
            f"Missing data stores ({', '.join(missing_data)}). "
            "Run scripts/profile_dataset.py and scripts/ingest_all.py."
        )

    return ReadinessReport(
        tool_mode=resolved_mode,
        data_ready=data_ready,
        llm_ready=llm_ok,
        ready=(resolved_mode == "real" and data_ready and llm_ok),
        chunk_counts=chunk_counts,
        missing_files=missing_files,
        components=components,
        missing=missing,
        warnings=warnings,
    )


def is_small_local_model(provider: str, model_name: str) -> bool:
    """Return True if ``provider`` is local Ollama running a model under 7B parameters."""
    if provider != "ollama":
        return False
    min_b = float(os.getenv("LLM_MIN_LOCAL_PARAMS_B", "7"))
    match = re.search(r":([0-9]+(?:\.[0-9]+)?)b\b", model_name.lower())
    if match:
        return float(match.group(1)) < min_b
    return False


def _configured_providers(settings: Any) -> list[str]:
    """Return providers that have credentials or an explicitly enabled local runtime."""
    configured: list[str] = []
    for provider in ("gemini", "groq", "ollama"):
        if provider == "ollama":
            if bool(getattr(settings, "llm_ollama_enabled", False)):
                configured.append(provider)
            continue
        if settings.get_api_key(provider):  # type: ignore[arg-type]
            configured.append(provider)
    return configured


async def check_llm_health() -> tuple[bool, bool, dict[str, dict[str, Any]], str]:
    """Probe every configured provider with one tiny call and record diagnostics.

    The returned mapping keeps the historical ``fast`` / ``reasoning`` role
    entries used by the readiness endpoint, and adds a ``providers`` entry with
    one record per configured provider.  A report can therefore distinguish
    "primary provider failed and a fallback answered" from "only the small
    local Ollama model answered".
    """
    from core.llm.config import load_llm_settings
    from core.llm.factory import get_llm
    from core.llm.structured import invoke_structured_with_fallback

    class _Ping(BaseModel):
        ok: bool

    settings = load_llm_settings()
    configured = _configured_providers(settings)
    provider_checks: dict[str, dict[str, Any]] = {}
    any_ok = False
    only_small_local = True

    for provider in configured:
        try:
            llm = get_llm(task="fast", provider=provider, use_cache=False)  # type: ignore[arg-type]
            ping = await invoke_structured_with_fallback(
                llm, _Ping, 'Respond ONLY with valid JSON: {"ok": true}'
            )
            _ = ping.ok
            model_name = llm.provider_chain[0][1] if llm.provider_chain else "unknown"
            small = is_small_local_model(provider, model_name)
            if not small:
                only_small_local = False
            any_ok = True
            provider_checks[provider] = {
                "configured": True,
                "success": True,
                "provider": provider,
                "model": model_name,
                "degraded_local": small,
                "error": "",
            }
        except Exception as exc:
            provider_checks[provider] = {
                "configured": True,
                "success": False,
                "provider": provider,
                "model": "",
                "degraded_local": False,
                "error": f"{type(exc).__name__}: {str(exc)[:220]}",
            }

    for provider in ("gemini", "groq", "ollama"):
        if provider not in provider_checks:
            provider_checks[provider] = {
                "configured": False,
                "success": False,
                "provider": provider,
                "model": "",
                "degraded_local": False,
                "error": "Provider not configured.",
            }

    roles: dict[str, dict[str, Any]] = {"providers": provider_checks}
    healthy = [p for p, info in provider_checks.items() if info.get("success")]
    for role in ("fast", "reasoning"):
        chain = list(settings.get_provider_chain(task=role))  # type: ignore[arg-type]
        chosen = next((p for p in chain if p in healthy), None)
        if chosen is None:
            roles[role] = {
                "ready": False,
                "error": "No configured provider in this role's chain answered the readiness check.",
            }
            continue
        info = provider_checks[chosen]
        roles[role] = {
            "ready": True,
            "provider": chosen,
            "model": settings.get_model_name(chosen, role),  # type: ignore[arg-type]
            "degraded_local": bool(info.get("degraded_local")),
        }

    if not any_ok:
        return False, False, roles, "No LLM provider answered the readiness check."
    if only_small_local:
        return (
            False,
            True,
            roles,
            "Only a small local Ollama model (<7B) answered; results may be incomplete.",
        )
    return True, False, roles, "LLM providers healthy."


def format_readiness_banner(report: ReadinessReport) -> str | None:
    """Return a user-facing banner string if mode is mock or stores are incomplete."""
    if report.tool_mode == "mock":
        return "Simulated data, not an answer (TOOL_MODE=mock)."
    if not report.data_ready:
        return (
            "Simulated data, not an answer: required data stores are missing "
            f"({', '.join(report.missing)})."
        )
    return None
