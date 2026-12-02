"""Read-only dataset profiling utilities for MWI Investigator (Division 1)."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPECTED_CATEGORIES: tuple[str, ...] = (
    "database",
    "documents",
    "emails",
    "logs",
    "slack",
)

_SQLITE_MAGIC = b"SQLite format 3\x00"
_ISO_UTC_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\b")
_ISO_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?$")
_BRACKET_TAG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\s+\[([A-Z0-9_]+)\]")
_KV_TOKEN_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)=([^\s]+)")
_PDF_COUNT_RE = re.compile(rb"/Type\s*/Pages\b[^>]*/Count\s+(\d+)")
_PDF_COUNT_ALT_RE = re.compile(rb"/Count\s+(\d+)\s*/Type\s*/Pages\b")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?![sA-Za-z])")


def _rel_posix(path: Path, root: Path) -> str:
    """Return a relative POSIX path string when possible."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _sanitize_root_label(root: Path) -> str:
    """Return a non-machine-specific relative label for dataset_root in outputs."""
    resolved = root.resolve()
    cwd = Path.cwd().resolve()
    if resolved == cwd:
        return "."
    if resolved.is_relative_to(cwd):
        return resolved.relative_to(cwd).as_posix()
    return root.name or "."


def _category_for(rel_path: str) -> str:
    parts = rel_path.split("/")
    return parts[0] if len(parts) > 1 else "(root)"


def _is_mostly_text(sample: bytes) -> bool:
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def discover_files(dataset_root: Path) -> tuple[list[Path], list[str], list[str]]:
    """Discover files recursively under dataset_root and record missing categories/empty dirs."""
    if not dataset_root.exists():
        raise FileNotFoundError(f"Dataset root does not exist: {dataset_root}")
    if not dataset_root.is_dir():
        raise NotADirectoryError(f"Dataset root is not a directory: {dataset_root}")

    warnings: list[str] = []
    missing_categories: list[str] = []
    for cat in EXPECTED_CATEGORIES:
        if not (dataset_root / cat).exists():
            missing_categories.append(cat)
            warnings.append(f"Expected category directory missing: {cat}/")

    files: list[Path] = []
    empty_dirs: list[str] = []
    for entry in sorted(dataset_root.rglob("*"), key=lambda p: p.as_posix()):
        if entry.is_dir():
            try:
                if not any(entry.iterdir()):
                    rel_dir = _rel_posix(entry, dataset_root)
                    empty_dirs.append(rel_dir)
                    warnings.append(f"Empty directory encountered: {rel_dir}/")
            except OSError as exc:
                warnings.append(f"Cannot list directory {_rel_posix(entry, dataset_root)}: {exc}")
        elif entry.is_file():
            files.append(entry)

    if not files:
        warnings.append("Dataset root contains no files.")
    return files, missing_categories, warnings


def _classify_json_text(text: str) -> tuple[str, bool, str | None]:
    stripped = text.lstrip()
    if not stripped:
        return "empty", False, "File contains only whitespace."
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return "json_array", True, None
        if isinstance(parsed, dict):
            return "json_object", True, None
        return "json_scalar", True, None
    except json.JSONDecodeError as full_err:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if lines:
            all_jsonl = True
            for ln in lines:
                try:
                    obj = json.loads(ln)
                    if not isinstance(obj, dict):
                        all_jsonl = False
                        break
                except json.JSONDecodeError:
                    all_jsonl = False
                    break
            if all_jsonl:
                return "jsonl", True, None
        return "malformed_json", False, f"Invalid JSON: {full_err.msg} (line {full_err.lineno})"


def detect_file_format(file_path: Path) -> dict[str, Any]:
    """Conservatively detect a file's format without mutating it."""
    ext = file_path.suffix.lower()
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        return {
            "extension": ext,
            "size_bytes": 0,
            "is_empty": False,
            "readable": False,
            "detected_format": "unreadable",
            "parseable": False,
            "warning": f"Cannot stat file: {exc}",
        }

    if size == 0:
        return {
            "extension": ext,
            "size_bytes": 0,
            "is_empty": True,
            "readable": True,
            "detected_format": "empty",
            "parseable": False,
            "warning": "File is empty (0 bytes).",
        }

    try:
        with file_path.open("rb") as fh:
            head = fh.read(4096)
    except OSError as exc:
        return {
            "extension": ext,
            "size_bytes": size,
            "is_empty": False,
            "readable": False,
            "detected_format": "unreadable",
            "parseable": False,
            "warning": f"Cannot read file: {exc}",
        }

    if head.startswith(_SQLITE_MAGIC):
        return {
            "extension": ext,
            "size_bytes": size,
            "is_empty": False,
            "readable": True,
            "detected_format": "sqlite",
            "parseable": True,
            "warning": None,
        }

    if ext == ".pdf" or head.startswith(b"%PDF-"):
        return {
            "extension": ext,
            "size_bytes": size,
            "is_empty": False,
            "readable": True,
            "detected_format": "pdf" if head.startswith(b"%PDF-") else "malformed_pdf",
            "parseable": head.startswith(b"%PDF-"),
            "warning": None if head.startswith(b"%PDF-") else "Missing %PDF- header.",
        }

    if ext == ".docx":
        try:
            with zipfile.ZipFile(file_path, "r") as zf:
                has_doc = "word/document.xml" in zf.namelist()
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "docx" if has_doc else "unknown_zip",
                "parseable": has_doc,
                "warning": None if has_doc else "ZIP archive lacks word/document.xml.",
            }
        except (zipfile.BadZipFile, OSError) as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "malformed_docx",
                "parseable": False,
                "warning": f"Invalid DOCX archive: {exc}",
            }

    if ext in {".json", ".jsonl"}:
        try:
            text = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "encoding_error_json",
                "parseable": False,
                "warning": f"UTF-8 decode failed for JSON text: {exc}",
            }
        except OSError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": False,
                "detected_format": "unreadable",
                "parseable": False,
                "warning": f"Cannot read JSON file: {exc}",
            }
        fmt, ok, warn = _classify_json_text(text)
        return {
            "extension": ext,
            "size_bytes": size,
            "is_empty": fmt == "empty",
            "readable": True,
            "detected_format": fmt,
            "parseable": ok,
            "warning": warn,
        }

    if ext == ".csv":
        try:
            with file_path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None)
            has_header = bool(header and any(cell.strip() for cell in header))
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "csv",
                "parseable": has_header,
                "warning": None if has_header else "CSV file has no readable header row.",
            }
        except UnicodeDecodeError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "encoding_error_csv",
                "parseable": False,
                "warning": f"UTF-8 decode failed for CSV: {exc}",
            }
        except csv.Error as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "malformed_csv",
                "parseable": False,
                "warning": f"CSV read error: {exc}",
            }
        except OSError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": False,
                "detected_format": "unreadable",
                "parseable": False,
                "warning": f"Cannot read CSV file: {exc}",
            }

    if ext in {".log", ".md", ".txt"}:
        try:
            file_path.read_text(encoding="utf-8")
            fmt = {".log": "text_log", ".md": "markdown", ".txt": "plain_text"}[ext]
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": fmt,
                "parseable": True,
                "warning": None,
            }
        except UnicodeDecodeError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": True,
                "detected_format": "encoding_error_text",
                "parseable": False,
                "warning": f"UTF-8 decode failed: {exc}",
            }
        except OSError as exc:
            return {
                "extension": ext,
                "size_bytes": size,
                "is_empty": False,
                "readable": False,
                "detected_format": "unreadable",
                "parseable": False,
                "warning": f"Cannot read text file: {exc}",
            }

    fmt = "unknown_text" if _is_mostly_text(head) else "unknown_binary"
    return {
        "extension": ext,
        "size_bytes": size,
        "is_empty": False,
        "readable": True,
        "detected_format": fmt,
        "parseable": False,
        "warning": f"Unrecognized file extension '{ext or '(none)'}'; detected as {fmt}.",
    }


def _profile_sqlite_table(cur: sqlite3.Cursor, table_name: str) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    quoted = f'"{table_name.replace(chr(34), chr(34) * 2)}"'
    row_count = cur.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
    pragma_cols = cur.execute(f"PRAGMA table_info({quoted})").fetchall()

    columns: list[dict[str, Any]] = []
    pk_cols: list[tuple[int, str]] = []
    datetime_candidates: list[dict[str, Any]] = []
    amount_candidates: list[str] = []

    for _, cname, ctype, notnull, default_val, pk_pos in pragma_cols:
        q_col = f'"{cname.replace(chr(34), chr(34) * 2)}"'
        null_count = cur.execute(f"SELECT COUNT(*) FROM {quoted} WHERE {q_col} IS NULL").fetchone()[0]
        columns.append(
            {
                "name": cname,
                "declared_type": ctype or "",
                "notnull": bool(notnull),
                "has_default": default_val is not None,
                "pk_position": int(pk_pos),
                "null_count": int(null_count),
            }
        )
        if pk_pos > 0:
            pk_cols.append((int(pk_pos), cname))

        lower_name = cname.lower()
        if lower_name.endswith(("_at", "_ts", "_date")) or "time" in lower_name or "date" in lower_name:
            non_null_vals = [
                str(r[0])
                for r in cur.execute(f"SELECT {q_col} FROM {quoted} WHERE {q_col} IS NOT NULL").fetchall()
            ]
            valid_iso = [v for v in non_null_vals if _ISO_DATE_LIKE_RE.match(v)]
            invalid_iso_count = len(non_null_vals) - len(valid_iso)
            iso_like = bool(non_null_vals and invalid_iso_count == 0)
            if valid_iso and invalid_iso_count > 0:
                warnings.append(
                    f"Column '{table_name}.{cname}' has {invalid_iso_count} non-ISO timestamp value(s)."
                )
            datetime_candidates.append(
                {
                    "column": cname,
                    "min": min(valid_iso) if valid_iso else None,
                    "max": max(valid_iso) if valid_iso else None,
                    "valid_iso_count": len(valid_iso),
                    "invalid_iso_count": invalid_iso_count,
                    "iso_like": iso_like,
                }
            )
        if any(tok in lower_name for tok in ("inr", "amount", "fee", "gross", "net", "pct")):
            amount_candidates.append(cname)

    pk_cols.sort(key=lambda item: item[0])
    primary_key = [name for _, name in pk_cols]
    duplicate_pk_count: int | None = None
    pk_null_count: int | None = None
    if primary_key:
        pk_expr = ", ".join(f'"{c.replace(chr(34), chr(34) * 2)}"' for c in primary_key)
        null_pred = " OR ".join(f'"{c.replace(chr(34), chr(34) * 2)}" IS NULL' for c in primary_key)
        pk_null_count = int(cur.execute(f"SELECT COUNT(*) FROM {quoted} WHERE {null_pred}").fetchone()[0])
        distinct_pk = cur.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT {pk_expr} FROM {quoted})"
        ).fetchone()[0]
        duplicate_pk_count = int(row_count - distinct_pk)
        if pk_null_count > 0:
            warnings.append(
                f"Table '{table_name}' has {pk_null_count} NULL primary key row(s)."
            )
        if duplicate_pk_count > 0:
            warnings.append(
                f"Table '{table_name}' has {duplicate_pk_count} duplicate/null primary key row(s)."
            )
    else:
        warnings.append(f"Table '{table_name}' has no declared primary key.")

    candidate_key_duplicates: dict[str, int] = {}
    for col in columns:
        cname = col["name"]
        if cname not in primary_key and (cname == "id" or cname.endswith("_id")):
            q_col = f'"{cname.replace(chr(34), chr(34) * 2)}"'
            non_null_cnt = row_count - col["null_count"]
            distinct_cnt = cur.execute(
                f"SELECT COUNT(DISTINCT {q_col}) FROM {quoted} WHERE {q_col} IS NOT NULL"
            ).fetchone()[0]
            dup_cnt = int(non_null_cnt - distinct_cnt)
            if dup_cnt > 0:
                candidate_key_duplicates[cname] = dup_cnt

    declared_fks = [
        {
            "from_column": fk[3],
            "to_table": fk[2],
            "to_column": fk[4],
            "relationship_type": "declared",
        }
        for fk in cur.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
    ]

    indexes = []
    for idx in cur.execute(f"PRAGMA index_list({quoted})").fetchall():
        q_idx = f'"{idx[1].replace(chr(34), chr(34) * 2)}"'
        idx_cols = [row[2] for row in cur.execute(f"PRAGMA index_info({q_idx})").fetchall()]
        indexes.append(
            {
                "name": idx[1],
                "unique": bool(idx[2]),
                "origin": idx[3],
                "columns": idx_cols,
            }
        )

    return (
        {
            "name": table_name,
            "row_count": int(row_count),
            "columns": columns,
            "primary_key": primary_key,
            "has_primary_key": bool(primary_key),
            "is_composite_primary_key": len(primary_key) > 1,
            "pk_null_count": pk_null_count,
            "duplicate_pk_count": duplicate_pk_count,
            "candidate_key_duplicates": candidate_key_duplicates,
            "declared_foreign_keys": declared_fks,
            "indexes": indexes,
            "datetime_candidates": datetime_candidates,
            "currency_or_numeric_candidates": amount_candidates,
        },
        warnings,
    )


def _discover_sqlite_relationships(
    cur: sqlite3.Cursor, tables: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Distinguish declared, empirically verified, and candidate relationships."""
    relationships: list[dict[str, Any]] = []
    pk_by_table = {t["name"]: t["primary_key"] for t in tables}
    declared_pairs: set[tuple[str, str, str, str]] = set()

    for t in tables:
        for fk in t["declared_foreign_keys"]:
            pair = (t["name"], fk["from_column"], fk["to_table"], fk["to_column"])
            declared_pairs.add(pair)
            relationships.append(
                {
                    "from_table": t["name"],
                    "from_column": fk["from_column"],
                    "to_table": fk["to_table"],
                    "to_column": fk["to_column"],
                    "category": "declared",
                }
            )

    for t in tables:
        for col in t["columns"]:
            cname = col["name"]
            if cname in t["primary_key"] or not (cname.endswith("_id") or cname.endswith("_by")):
                continue
            for target_table, target_pks in pk_by_table.items():
                if len(target_pks) != 1:
                    continue
                target_pk = target_pks[0]
                if (t["name"], cname, target_table, target_pk) in declared_pairs:
                    continue
                same_name = cname == target_pk
                self_mgr = t["name"] == "employees" and cname == "manager_id" and target_table == "employees"
                if not (same_name or self_mgr):
                    continue
                qt = f'"{t["name"].replace(chr(34), chr(34) * 2)}"'
                qc = f'"{cname.replace(chr(34), chr(34) * 2)}"'
                qtt = f'"{target_table.replace(chr(34), chr(34) * 2)}"'
                qtp = f'"{target_pk.replace(chr(34), chr(34) * 2)}"'
                non_null = cur.execute(
                    f"SELECT COUNT(*) FROM {qt} WHERE {qc} IS NOT NULL"
                ).fetchone()[0]
                matched = cur.execute(
                    f"SELECT COUNT(*) FROM {qt} a WHERE a.{qc} IS NOT NULL "
                    f"AND EXISTS (SELECT 1 FROM {qtt} b WHERE b.{qtp} = a.{qc})"
                ).fetchone()[0]
                category = "empirical" if (non_null > 0 and matched == non_null) else "candidate"
                relationships.append(
                    {
                        "from_table": t["name"],
                        "from_column": cname,
                        "to_table": target_table,
                        "to_column": target_pk,
                        "category": category,
                        "matched_rows": int(matched),
                        "non_null_rows": int(non_null),
                    }
                )
    return relationships


def profile_sqlite_database(db_path: Path, dataset_root: Path) -> dict[str, Any]:
    """Profile a SQLite database strictly using read-only URI mode."""
    rel_path = _rel_posix(db_path, dataset_root)
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    warnings: list[str] = []
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        return {
            "relative_path": rel_path,
            "readable": False,
            "error": str(exc),
            "tables": [],
            "views": [],
            "relationships": [],
            "warnings": [f"Cannot open SQLite DB read-only: {exc}"],
        }

    try:
        cur = conn.cursor()
        objs = cur.execute(
            "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        table_names = [name for otype, name in objs if otype == "table"]
        view_names = [name for otype, name in objs if otype == "view"]

        tables: list[dict[str, Any]] = []
        for tname in table_names:
            t_info, t_warns = _profile_sqlite_table(cur, tname)
            tables.append(t_info)
            warnings.extend(t_warns)

        integrity_rows = cur.execute("PRAGMA integrity_check").fetchall()
        integrity_ok = integrity_rows == [("ok",)]
        if not integrity_ok:
            warnings.append(f"PRAGMA integrity_check returned issues: {integrity_rows[:3]}")

        fk_violations = len(cur.execute("PRAGMA foreign_key_check").fetchall())
        if fk_violations > 0:
            warnings.append(f"PRAGMA foreign_key_check reported {fk_violations} violation(s).")

        relationships = _discover_sqlite_relationships(cur, tables)
        return {
            "relative_path": rel_path,
            "readable": True,
            "integrity_check_ok": integrity_ok,
            "table_count": len(tables),
            "view_count": len(view_names),
            "tables": tables,
            "views": view_names,
            "foreign_key_check_violations": fk_violations,
            "relationships": relationships,
            "warnings": warnings,
        }
    except sqlite3.Error as exc:
        return {
            "relative_path": rel_path,
            "readable": False,
            "error": str(exc),
            "tables": [],
            "views": [],
            "relationships": [],
            "warnings": [f"SQLite profiling error: {exc}"],
        }
    finally:
        conn.close()


def _summarize_json_records(records: list[Any]) -> dict[str, Any]:
    dict_records = [r for r in records if isinstance(r, dict)]
    keys = sorted({k for r in dict_records for k in r.keys()})
    ts_ranges: dict[str, dict[str, Any]] = {}
    id_uniqueness: dict[str, dict[str, int]] = {}
    ts_warnings: list[str] = []

    for key in keys:
        low = key.lower()
        if low.endswith(("_utc", "_at", "_ts")) or low in {"timestamp", "thread_ts"}:
            valid_vals: list[str] = []
            missing_or_null = 0
            invalid_fmt = 0
            for r in dict_records:
                if key not in r or r[key] is None or r[key] == "":
                    missing_or_null += 1
                else:
                    s_val = str(r[key])
                    if _ISO_DATE_LIKE_RE.match(s_val):
                        valid_vals.append(s_val)
                    else:
                        invalid_fmt += 1
            ts_ranges[key] = {
                "min": min(valid_vals) if valid_vals else None,
                "max": max(valid_vals) if valid_vals else None,
                "valid_count": len(valid_vals),
                "missing_or_null_count": missing_or_null,
                "invalid_format_count": invalid_fmt,
                "total_records": len(dict_records),
            }
            if invalid_fmt > 0:
                ts_warnings.append(
                    f"Timestamp field '{key}' has {invalid_fmt} invalid format value(s)."
                )
            if missing_or_null > 0:
                ts_warnings.append(
                    f"Timestamp field '{key}' is missing/null in {missing_or_null} of {len(dict_records)} record(s)."
                )
        if key == "id" or key.endswith("_id"):
            vals = [r[key] for r in dict_records if r.get(key) is not None and not isinstance(r[key], (list, dict))]
            if vals:
                id_uniqueness[key] = {"non_null": len(vals), "distinct": len(set(vals))}

    return {
        "record_count": len(records),
        "keys": keys,
        "timestamp_ranges": ts_ranges,
        "id_field_stats": id_uniqueness,
        "warnings": ts_warnings,
    }


def inspect_structured_file(
    file_path: Path, fmt_info: dict[str, Any], dataset_root: Path
) -> dict[str, Any]:
    """Inspect CSV, JSON, JSONL, or plain-text log structure without exposing sensitive raw values."""
    rel_path = _rel_posix(file_path, dataset_root)
    fmt = fmt_info["detected_format"]

    if fmt in {"json_array", "json_object", "jsonl"}:
        text = file_path.read_text(encoding="utf-8")
        if fmt == "jsonl":
            records = [json.loads(ln) for ln in text.splitlines() if ln.strip()]
            summary = _summarize_json_records(records)
            summary["line_count"] = len(text.splitlines())
        elif fmt == "json_array":
            data = json.loads(text)
            summary = _summarize_json_records(data)
        else:
            obj = json.loads(text)
            summary = {"top_level_keys": sorted(obj.keys()), "record_count": 1, "warnings": []}
        summary["relative_path"] = rel_path
        summary["detected_format"] = fmt
        return summary

    if fmt == "csv":
        with file_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = list(reader.fieldnames or [])
            row_count = 0
            ts_col_names = [
                c for c in fieldnames if "time" in c.lower() or "date" in c.lower() or c.endswith(("_at", "_utc"))
            ]
            ts_valid: dict[str, list[str]] = {c: [] for c in ts_col_names}
            ts_missing: Counter[str] = Counter()
            ts_invalid: Counter[str] = Counter()
            empty_counts: Counter[str] = Counter()
            for row in reader:
                row_count += 1
                for col in fieldnames:
                    val = row.get(col)
                    if val is None or val == "":
                        empty_counts[col] += 1
                        if col in ts_valid:
                            ts_missing[col] += 1
                    elif col in ts_valid:
                        if _ISO_DATE_LIKE_RE.match(val):
                            ts_valid[col].append(val)
                        else:
                            ts_invalid[col] += 1
        csv_warnings: list[str] = []
        ts_ranges: dict[str, dict[str, Any]] = {}
        for c in ts_col_names:
            vals = ts_valid[c]
            ts_ranges[c] = {
                "min": min(vals) if vals else None,
                "max": max(vals) if vals else None,
                "valid_count": len(vals),
                "missing_or_null_count": int(ts_missing[c]),
                "invalid_format_count": int(ts_invalid[c]),
                "total_rows": row_count,
            }
            if ts_invalid[c] > 0:
                csv_warnings.append(
                    f"CSV timestamp column '{c}' has {ts_invalid[c]} invalid format value(s)."
                )
            if ts_missing[c] > 0:
                csv_warnings.append(
                    f"CSV timestamp column '{c}' is empty/null in {ts_missing[c]} of {row_count} row(s)."
                )
        return {
            "relative_path": rel_path,
            "detected_format": "csv",
            "columns": fieldnames,
            "row_count": row_count,
            "empty_cell_counts": dict(empty_counts),
            "timestamp_ranges": ts_ranges,
            "warnings": csv_warnings,
        }

    if fmt == "text_log":
        lines = file_path.read_text(encoding="utf-8").splitlines()
        iso_count = 0
        timestamps: list[str] = []
        kv_lines = 0
        kv_keys: set[str] = set()
        bracket_tags: Counter[str] = Counter()
        for line in lines:
            if not line.strip():
                continue
            ts_m = _ISO_UTC_PREFIX_RE.match(line)
            if ts_m:
                iso_count += 1
                timestamps.append(ts_m.group(1))
            tag_m = _BRACKET_TAG_RE.match(line)
            if tag_m:
                bracket_tags[tag_m.group(1)] += 1
            tokens = _KV_TOKEN_RE.findall(line)
            if tokens:
                kv_lines += 1
                for k, _ in tokens:
                    kv_keys.add(k)
        non_empty = sum(1 for ln in lines if ln.strip())
        line_style = "key_value" if kv_lines == non_empty else ("mixed_kv_and_prose" if kv_lines > 0 else "prose_or_syslog")
        log_warnings: list[str] = []
        if iso_count < non_empty:
            log_warnings.append(
                f"{non_empty - iso_count} of {non_empty} non-empty line(s) lack a leading ISO-8601 UTC timestamp."
            )
        return {
            "relative_path": rel_path,
            "detected_format": "text_log",
            "line_style": line_style,
            "line_count": len(lines),
            "non_empty_lines": non_empty,
            "iso_utc_prefixed_lines": iso_count,
            "key_value_lines": kv_lines,
            "discovered_kv_keys": sorted(kv_keys),
            "bracket_tags": dict(bracket_tags),
            "timestamp_range": {"min": min(timestamps), "max": max(timestamps)} if timestamps else None,
            "warnings": log_warnings,
        }

    return {"relative_path": rel_path, "detected_format": fmt, "warnings": []}


def inspect_document_file(
    file_path: Path, fmt_info: dict[str, Any], dataset_root: Path
) -> dict[str, Any]:
    """Perform non-competing metadata inspection of PDF, DOCX, Markdown, and TXT documents."""
    rel_path = _rel_posix(file_path, dataset_root)
    fmt = fmt_info["detected_format"]

    if fmt == "pdf":
        data = file_path.read_bytes()
        encrypted = b"/Encrypt" in data
        counts = [int(x) for x in _PDF_COUNT_RE.findall(data)]
        if not counts:
            counts = [int(x) for x in _PDF_COUNT_ALT_RE.findall(data)]
        raw_pages = len(_PDF_PAGE_RE.findall(data))
        stream_pages = 0
        has_text_ops = b"BT" in data and b"ET" in data
        for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
            try:
                decompressed = zlib.decompress(match.group(1))
                stream_pages += len(_PDF_PAGE_RE.findall(decompressed))
                if b"BT" in decompressed and b"ET" in decompressed:
                    has_text_ops = True
            except zlib.error:
                continue
        page_count = max(counts) if counts else (raw_pages + stream_pages or None)
        return {
            "relative_path": rel_path,
            "detected_format": "pdf",
            "readable": fmt_info["parseable"],
            "encrypted": encrypted,
            "page_count": page_count,
            "text_extractable_hint": bool(b"/Font" in data and has_text_ops),
        }

    if fmt == "docx":
        with zipfile.ZipFile(file_path, "r") as zf:
            names = zf.namelist()
            has_doc = "word/document.xml" in names
            xml_bytes = len(zf.read("word/document.xml")) if has_doc else 0
            media_count = sum(1 for n in names if n.startswith("word/media/"))
        return {
            "relative_path": rel_path,
            "detected_format": "docx",
            "readable": has_doc,
            "document_xml_bytes": xml_bytes,
            "embedded_media_count": media_count,
        }

    if fmt in {"markdown", "plain_text"}:
        lines = file_path.read_text(encoding="utf-8").splitlines()
        info: dict[str, Any] = {
            "relative_path": rel_path,
            "detected_format": fmt,
            "readable": True,
            "line_count": len(lines),
        }
        if fmt == "markdown":
            info["heading_count"] = sum(1 for ln in lines if ln.lstrip().startswith("#"))
        return info

    return {"relative_path": rel_path, "detected_format": fmt, "readable": fmt_info["readable"]}


def profile_dataset(dataset_root: str | Path) -> dict[str, Any]:
    """Run full read-only profiling across the dataset directory."""
    root = Path(dataset_root)
    files, missing_categories, warnings = discover_files(root)

    inventory: list[dict[str, Any]] = []
    sqlite_profiles: list[dict[str, Any]] = []
    structured_profiles: list[dict[str, Any]] = []
    document_profiles: list[dict[str, Any]] = []

    category_counts: Counter[str] = Counter()
    ext_counts: Counter[str] = Counter()
    format_counts: Counter[str] = Counter()
    empty_files: list[str] = []
    unreadable_files: list[str] = []
    unknown_formats: list[str] = []
    total_bytes = 0

    for file_path in files:
        rel_path = _rel_posix(file_path, root)
        cat = _category_for(rel_path)
        category_counts[cat] += 1

        fmt_info = detect_file_format(file_path)
        total_bytes += fmt_info["size_bytes"]
        ext_counts[fmt_info["extension"] or "(none)"] += 1
        format_counts[fmt_info["detected_format"]] += 1

        if fmt_info["is_empty"]:
            empty_files.append(rel_path)
        if not fmt_info["readable"]:
            unreadable_files.append(rel_path)
        if fmt_info["detected_format"].startswith("unknown"):
            unknown_formats.append(rel_path)
        if fmt_info["warning"]:
            warnings.append(f"{rel_path}: {fmt_info['warning']}")

        entry = {
            "relative_path": rel_path,
            "category": cat,
            **fmt_info,
        }
        inventory.append(entry)

        if not fmt_info["readable"] or not fmt_info["parseable"]:
            continue

        try:
            fmt = fmt_info["detected_format"]
            if fmt == "sqlite":
                db_prof = profile_sqlite_database(file_path, root)
                sqlite_profiles.append(db_prof)
                warnings.extend(f"{rel_path}: {w}" for w in db_prof.get("warnings", []))
            elif fmt in {"csv", "json_array", "json_object", "jsonl", "text_log"}:
                sf_prof = inspect_structured_file(file_path, fmt_info, root)
                structured_profiles.append(sf_prof)
                warnings.extend(f"{rel_path}: {w}" for w in sf_prof.get("warnings", []))
            elif fmt in {"pdf", "docx"} or (cat == "documents" and fmt in {"markdown", "plain_text"}):
                document_profiles.append(inspect_document_file(file_path, fmt_info, root))
        except Exception as exc:
            warnings.append(f"{rel_path}: Unexpected profiling error: {exc}")

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset_root": _sanitize_root_label(root),
        "summary": {
            "total_files": len(files),
            "total_bytes": total_bytes,
            "missing_expected_categories": missing_categories,
            "counts_by_category": dict(sorted(category_counts.items())),
            "counts_by_extension": dict(sorted(ext_counts.items())),
            "counts_by_format": dict(sorted(format_counts.items())),
            "empty_files": empty_files,
            "unreadable_files": unreadable_files,
            "unknown_format_files": unknown_formats,
            "warning_count": len(warnings),
        },
        "warnings": warnings,
        "inventory": inventory,
        "sqlite_databases": sqlite_profiles,
        "structured_files": structured_profiles,
        "documents": document_profiles,
    }


def generate_markdown_summary(profile: dict[str, Any]) -> str:
    """Render a sanitized human-readable Markdown report from a dataset profile."""
    s = profile["summary"]
    lines: list[str] = [
        "# Dataset Profile Summary",
        "",
        f"- **Generated (UTC):** `{profile['generated_at_utc']}`",
        f"- **Total Files:** `{s['total_files']}`",
        f"- **Total Size (bytes):** `{s['total_bytes']}`",
        f"- **Warnings:** `{s['warning_count']}`",
        "",
        "## Category Counts",
        "",
    ]
    for cat, cnt in s["counts_by_category"].items():
        lines.append(f"- `{cat}`: {cnt}")

    lines.extend(["", "## Detected Formats", ""])
    for fmt, cnt in s["counts_by_format"].items():
        lines.append(f"- `{fmt}`: {cnt}")

    if profile["sqlite_databases"]:
        lines.extend(["", "## SQLite Databases", ""])
        for db in profile["sqlite_databases"]:
            lines.append(f"### `{db['relative_path']}`")
            if not db.get("readable"):
                lines.append(f"- Unreadable: {db.get('error')}")
                continue
            lines.append(
                f"- Integrity Check OK: `{db.get('integrity_check_ok')}`, "
                f"Tables: `{db['table_count']}`, Views: `{db['view_count']}`, "
                f"FK Check Violations: `{db['foreign_key_check_violations']}`"
            )
            lines.append("")
            lines.append("| Table | Rows | Primary Key | Declared FKs |")
            lines.append("| :--- | ---: | :--- | ---: |")
            for tbl in db["tables"]:
                pk = ", ".join(tbl["primary_key"]) if tbl["primary_key"] else "(none)"
                lines.append(
                    f"| `{tbl['name']}` | {tbl['row_count']} | `{pk}` | {len(tbl['declared_foreign_keys'])} |"
                )

    if profile["structured_files"]:
        lines.extend(["", "## Structured & Log Files", ""])
        lines.append("| File | Format | Records / Lines |")
        lines.append("| :--- | :--- | ---: |")
        for sf in profile["structured_files"]:
            cnt = sf.get("row_count", sf.get("record_count", sf.get("line_count", "-")))
            lines.append(f"| `{sf['relative_path']}` | `{sf['detected_format']}` | {cnt} |")

    if profile["documents"]:
        lines.extend(["", "## Documents Inventory", ""])
        lines.append("| File | Format | Readable | Pages / Lines |")
        lines.append("| :--- | :--- | :--- | ---: |")
        for doc in profile["documents"]:
            metric = doc.get("page_count", doc.get("line_count", "-"))
            lines.append(
                f"| `{doc['relative_path']}` | `{doc['detected_format']}` | {doc.get('readable')} | {metric} |"
            )

    if profile["warnings"]:
        lines.extend(["", "## Warnings", ""])
        for w in profile["warnings"]:
            lines.append(f"- {w}")

    return "\n".join(lines) + "\n"


def write_profile_outputs(
    profile: dict[str, Any], output_dir: str | Path
) -> tuple[Path, Path]:
    """Write machine-readable JSON and Markdown summary outputs to output_dir."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "dataset_profile.json"
    md_path = out / "dataset_profile_summary.md"
    json_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    md_path.write_text(generate_markdown_summary(profile), encoding="utf-8")
    return json_path, md_path
