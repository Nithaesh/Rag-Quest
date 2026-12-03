"""Structured log ingestion preserving physical line locators and raw records (Division 2)."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

from core.structured.schema import parse_utc_timestamp

_LEADING_TS_RE = re.compile(r"^(\S+)\s+(.*)$")
_TAGGED_PREFIX_RE = re.compile(r"^\[([A-Z0-9_]+)\]\s+(.*)$")
_SYSLOG_PROC_RE = re.compile(r"^(?:[A-Za-z0-9_.-]+\s+)?[A-Za-z0-9_.-]+(?:\([^)]+\))?(?:\[\d+\])?:\s+")
_KV_PAIR_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=(?:"((?:[^"\\]|\\.)*)"|(\S+))')


@dataclass(frozen=True)
class LogRecord:
    """Normalized representation of a single raw log or CSV event preserving provenance."""

    event_id: str
    source_file: str
    source_path: str
    physical_line_start: int
    physical_line_end: int
    physical_line_locator: str
    data_row_index: int | None
    record_kind: str
    parse_status: str
    timestamp_raw: str | None
    timestamp_utc: str | None
    timestamp_status: str
    tag: str | None
    fields: dict[str, Any]
    unparsed_message: str | None
    raw_text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _PhysicalLineTrackingIterator:
    """Line iterator tracking 1-based physical lines consumed by Python's csv.reader."""

    def __init__(self, lines: Iterator[str]) -> None:
        self._lines = iter(lines)
        self.line_num = 0
        self.buffered_raw: list[str] = []

    def __iter__(self) -> _PhysicalLineTrackingIterator:
        return self

    def __next__(self) -> str:
        line = next(self._lines)
        self.line_num += 1
        self.buffered_raw.append(line.rstrip("\r\n"))
        return line

    def pop_raw_block(self) -> str:
        block = "\n".join(self.buffered_raw)
        self.buffered_raw.clear()
        return block


def _rel_or_name(path: Path, dataset_root: Path | None) -> str:
    if dataset_root is not None:
        try:
            return path.resolve().relative_to(dataset_root.resolve()).as_posix()
        except ValueError:
            pass
    return path.name


def _make_event_id(source_file: str, line_start: int) -> str:
    return f"LOG:{source_file}:{line_start}"


def _parse_kv_pairs_strict(payload: str) -> dict[str, str] | None:
    """Parse key=value pairs only when the entire payload consists of valid k=v tokens."""
    pos = 0
    length = len(payload)
    parsed: dict[str, str] = {}
    while pos < length:
        while pos < length and payload[pos].isspace():
            pos += 1
        if pos >= length:
            break
        match = _KV_PAIR_RE.match(payload, pos)
        if not match:
            return None
        key = match.group(1)
        val = match.group(2) if match.group(2) is not None else match.group(3)
        parsed[key] = val.replace('\\"', '"') if match.group(2) is not None else val
        pos = match.end()
    return parsed if parsed else None


def _parse_text_log_line(
    raw_line: str,
    line_num: int,
    source_file: str,
    source_path: str,
) -> LogRecord:
    locator = f"[LOG: {source_file}:{line_num}]"
    event_id = _make_event_id(source_file, line_num)
    ts_match = _LEADING_TS_RE.match(raw_line)
    if not ts_match:
        return LogRecord(
            event_id=event_id,
            source_file=source_file,
            source_path=source_path,
            physical_line_start=line_num,
            physical_line_end=line_num,
            physical_line_locator=locator,
            data_row_index=None,
            record_kind="unparsed",
            parse_status="prose_unstructured",
            timestamp_raw=None,
            timestamp_utc=None,
            timestamp_status="missing",
            tag=None,
            fields={},
            unparsed_message=raw_line,
            raw_text=raw_line,
        )

    candidate_ts, rest = ts_match.group(1), ts_match.group(2)
    parsed_ts = parse_utc_timestamp(candidate_ts)
    if parsed_ts.status in {"invalid", "ambiguous_no_tz"} and not re.match(r"^\d{4}-\d{2}-\d{2}", candidate_ts):
        parsed_ts = parse_utc_timestamp(None)
        rest = raw_line

    tag: str | None = None
    body = rest
    tag_match = _TAGGED_PREFIX_RE.match(rest)
    if tag_match:
        tag = tag_match.group(1)
        body = tag_match.group(2)

    if not _SYSLOG_PROC_RE.match(body):
        kv_fields = _parse_kv_pairs_strict(body)
        if kv_fields is not None:
            return LogRecord(
                event_id=event_id,
                source_file=source_file,
                source_path=source_path,
                physical_line_start=line_num,
                physical_line_end=line_num,
                physical_line_locator=locator,
                data_row_index=None,
                record_kind="kv_log",
                parse_status="parsed",
                timestamp_raw=parsed_ts.raw,
                timestamp_utc=parsed_ts.utc_iso,
                timestamp_status=parsed_ts.status,
                tag=tag,
                fields=kv_fields,
                unparsed_message=None,
                raw_text=raw_line,
            )

    if tag is not None:
        kind = "tagged_prose"
    elif _SYSLOG_PROC_RE.match(body):
        kind = "syslog_prose"
    else:
        kind = "unparsed"
    return LogRecord(
        event_id=event_id,
        source_file=source_file,
        source_path=source_path,
        physical_line_start=line_num,
        physical_line_end=line_num,
        physical_line_locator=locator,
        data_row_index=None,
        record_kind=kind,
        parse_status="prose_unstructured",
        timestamp_raw=parsed_ts.raw,
        timestamp_utc=parsed_ts.utc_iso,
        timestamp_status=parsed_ts.status,
        tag=tag,
        fields={},
        unparsed_message=body,
        raw_text=raw_line,
    )


def _detect_json_log_mode(file_path: Path) -> str:
    """Distinguish JSON array, pretty-printed single JSON object, vs JSONL."""
    try:
        with file_path.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                stripped = line.lstrip()
                if not stripped:
                    continue
                if stripped.startswith("["):
                    try:
                        data = json.loads(file_path.read_text(encoding="utf-8-sig"))
                        if isinstance(data, list):
                            return "json_array"
                    except json.JSONDecodeError:
                        return "jsonl"
                if stripped.startswith("{"):
                    try:
                        json.loads(stripped)
                        return "jsonl"
                    except json.JSONDecodeError:
                        try:
                            obj = json.loads(file_path.read_text(encoding="utf-8-sig"))
                            if isinstance(obj, dict):
                                return "json_object"
                        except json.JSONDecodeError:
                            return "jsonl"
                return "jsonl"
    except UnicodeDecodeError:
        return "jsonl"
    return "jsonl"


def _extract_timestamp_from_mapping(mapping: dict[str, Any]) -> tuple[str | None, str | None, str]:
    for key in ("timestamp_utc", "timestamp", "created_at", "ts"):
        if key in mapping:
            parsed = parse_utc_timestamp(mapping.get(key))
            return parsed.raw, parsed.utc_iso, parsed.status
    return None, None, "missing"


def iter_log_records(
    file_path: str | Path,
    dataset_root: str | Path | None = None,
) -> Iterator[LogRecord]:
    """Stream LogRecord objects from JSONL, JSON array/object, CSV, or mixed plain-text logs."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Log file not found: {path}")

    root_path = Path(dataset_root) if dataset_root is not None else None
    source_file = path.name
    source_path = _rel_or_name(path, root_path)
    ext = path.suffix.lower()

    if ext in {".json", ".jsonl"}:
        mode = _detect_json_log_mode(path)
        if mode in {"json_array", "json_object"}:
            parsed = json.loads(path.read_text(encoding="utf-8-sig"))
            items = parsed if mode == "json_array" else [parsed]
            kind = "json_array_item" if mode == "json_array" else "json_object"
            for idx, item in enumerate(items, start=1):
                raw_text = json.dumps(item, ensure_ascii=False)
                locator = f"[LOG: {source_file}:{idx}]"
                event_id = _make_event_id(source_file, idx)
                if isinstance(item, dict):
                    ts_raw, ts_utc, ts_status = _extract_timestamp_from_mapping(item)
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=idx,
                        physical_line_end=idx,
                        physical_line_locator=locator,
                        data_row_index=idx - 1,
                        record_kind=kind,
                        parse_status="parsed",
                        timestamp_raw=ts_raw,
                        timestamp_utc=ts_utc,
                        timestamp_status=ts_status,
                        tag=None,
                        fields=dict(item),
                        unparsed_message=None,
                        raw_text=raw_text,
                    )
                else:
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=idx,
                        physical_line_end=idx,
                        physical_line_locator=locator,
                        data_row_index=idx - 1,
                        record_kind="malformed",
                        parse_status="malformed",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={},
                        unparsed_message=raw_text,
                        raw_text=raw_text,
                    )
            return

        with path.open("rb") as fh:
            for line_num, raw_bytes in enumerate(fh, start=1):
                if line_num == 1 and raw_bytes.startswith(b"\xef\xbb\xbf"):
                    raw_bytes = raw_bytes[3:]
                stripped_bytes = raw_bytes.rstrip(b"\r\n")
                if not stripped_bytes.strip():
                    continue
                locator = f"[LOG: {source_file}:{line_num}]"
                event_id = _make_event_id(source_file, line_num)
                try:
                    raw_line = stripped_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    lossy = stripped_bytes.decode("utf-8", errors="replace")
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=line_num,
                        physical_line_end=line_num,
                        physical_line_locator=locator,
                        data_row_index=None,
                        record_kind="malformed",
                        parse_status="encoding_error",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={},
                        unparsed_message=f"UTF-8 decode error: {exc}",
                        raw_text=lossy,
                    )
                    continue
                try:
                    obj = json.loads(raw_line)
                except json.JSONDecodeError as exc:
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=line_num,
                        physical_line_end=line_num,
                        physical_line_locator=locator,
                        data_row_index=None,
                        record_kind="malformed",
                        parse_status="malformed",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={},
                        unparsed_message=f"JSONDecodeError: {exc.msg}",
                        raw_text=raw_line,
                    )
                    continue
                if isinstance(obj, dict):
                    ts_raw, ts_utc, ts_status = _extract_timestamp_from_mapping(obj)
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=line_num,
                        physical_line_end=line_num,
                        physical_line_locator=locator,
                        data_row_index=None,
                        record_kind="jsonl",
                        parse_status="parsed",
                        timestamp_raw=ts_raw,
                        timestamp_utc=ts_utc,
                        timestamp_status=ts_status,
                        tag=None,
                        fields=obj,
                        unparsed_message=None,
                        raw_text=raw_line,
                    )
                else:
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=line_num,
                        physical_line_end=line_num,
                        physical_line_locator=locator,
                        data_row_index=None,
                        record_kind="malformed",
                        parse_status="malformed",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={},
                        unparsed_message=raw_line,
                        raw_text=raw_line,
                    )
        return

    if ext == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            tracker = _PhysicalLineTrackingIterator(fh)
            reader = csv.reader(tracker)
            try:
                header = next(reader)
            except (StopIteration, csv.Error):
                return
            tracker.pop_raw_block()
            data_idx = 0
            while True:
                start_line = tracker.line_num + 1
                try:
                    row = next(reader)
                except StopIteration:
                    break
                except csv.Error as exc:
                    end_line = tracker.line_num
                    raw_block = tracker.pop_raw_block()
                    yield LogRecord(
                        event_id=_make_event_id(source_file, start_line),
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=start_line,
                        physical_line_end=max(start_line, end_line),
                        physical_line_locator=f"[LOG: {source_file}:{start_line}]",
                        data_row_index=data_idx,
                        record_kind="malformed",
                        parse_status="malformed",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={},
                        unparsed_message=f"CSV error: {exc}",
                        raw_text=raw_block,
                    )
                    break
                end_line = tracker.line_num
                raw_block = tracker.pop_raw_block()
                if not row:
                    continue
                locator = f"[LOG: {source_file}:{start_line}]"
                event_id = _make_event_id(source_file, start_line)
                if len(row) != len(header):
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=start_line,
                        physical_line_end=end_line,
                        physical_line_locator=locator,
                        data_row_index=data_idx,
                        record_kind="malformed",
                        parse_status="malformed",
                        timestamp_raw=None,
                        timestamp_utc=None,
                        timestamp_status="missing",
                        tag=None,
                        fields={"raw_cells": row},
                        unparsed_message=f"CSV column count mismatch: expected {len(header)}, got {len(row)}",
                        raw_text=raw_block,
                    )
                else:
                    row_dict = dict(zip(header, row))
                    ts_raw, ts_utc, ts_status = _extract_timestamp_from_mapping(row_dict)
                    yield LogRecord(
                        event_id=event_id,
                        source_file=source_file,
                        source_path=source_path,
                        physical_line_start=start_line,
                        physical_line_end=end_line,
                        physical_line_locator=locator,
                        data_row_index=data_idx,
                        record_kind="csv_row",
                        parse_status="parsed",
                        timestamp_raw=ts_raw,
                        timestamp_utc=ts_utc,
                        timestamp_status=ts_status,
                        tag=None,
                        fields=row_dict,
                        unparsed_message=None,
                        raw_text=raw_block,
                    )
                data_idx += 1
        return

    with path.open("rb") as fh:
        for line_num, raw_bytes in enumerate(fh, start=1):
            stripped_bytes = raw_bytes.rstrip(b"\r\n")
            if not stripped_bytes.strip():
                continue
            try:
                raw_line = stripped_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                lossy = stripped_bytes.decode("utf-8", errors="replace")
                yield LogRecord(
                    event_id=_make_event_id(source_file, line_num),
                    source_file=source_file,
                    source_path=source_path,
                    physical_line_start=line_num,
                    physical_line_end=line_num,
                    physical_line_locator=f"[LOG: {source_file}:{line_num}]",
                    data_row_index=None,
                    record_kind="malformed",
                    parse_status="encoding_error",
                    timestamp_raw=None,
                    timestamp_utc=None,
                    timestamp_status="missing",
                    tag=None,
                    fields={},
                    unparsed_message=f"UTF-8 decode error: {exc}",
                    raw_text=lossy,
                )
                continue
            yield _parse_text_log_line(raw_line, line_num, source_file, source_path)


def load_log_file(
    file_path: str | Path,
    dataset_root: str | Path | None = None,
) -> tuple[list[LogRecord], dict[str, Any]]:
    """Load all records from a single log file and return an ingestion summary."""
    records = list(iter_log_records(file_path, dataset_root=dataset_root))
    kind_counts = Counter(r.record_kind for r in records)
    parse_counts = Counter(r.parse_status for r in records)
    ts_counts = Counter(r.timestamp_status for r in records)
    summary = {
        "source_file": Path(file_path).name,
        "total_records": len(records),
        "record_kinds": dict(sorted(kind_counts.items())),
        "parse_statuses": dict(sorted(parse_counts.items())),
        "timestamp_statuses": dict(sorted(ts_counts.items())),
    }
    return records, summary


_NON_LOG_EXTS: frozenset[str] = frozenset(
    {".db", ".sqlite", ".duckdb", ".pdf", ".docx", ".md", ".txt", ".csv"}
)
_EXCLUDED_JSON_NAMES: frozenset[str] = frozenset(
    {
        "messages.json",
        "messages.jsonl",
        "emails.json",
        "emails.jsonl",
        "channels.json",
        "users.json",
        "groups.json",
        "dms.json",
        "mpims.json",
        "integration_logs.json",
    }
)


def is_log_source_file(path: Path) -> bool:
    """Return True iff ``path`` is a log/audit file (never DBs, docs, or Slack/email JSON)."""
    if not path.is_file():
        return False
    ext = path.suffix.lower()
    name_low = path.name.lower()
    if ext in _NON_LOG_EXTS or name_low in _EXCLUDED_JSON_NAMES:
        return False
    if ext == ".log":
        return True
    return bool(ext in {".json", ".jsonl"} and ("audit" in name_low or "log" in name_low))


def load_logs_directory(
    logs_dir: str | Path,
    dataset_root: str | Path | None = None,
) -> dict[str, Any]:
    """Ingest all log files in logs_dir and return per-file summaries and record counts."""
    dir_path = Path(logs_dir)
    if not dir_path.is_dir():
        raise NotADirectoryError(f"Logs directory not found: {dir_path}")

    files = sorted(p for p in dir_path.iterdir() if is_log_source_file(p))
    summaries: dict[str, dict[str, Any]] = {}
    records_by_file: dict[str, list[LogRecord]] = {}
    for fpath in files:
        recs, summ = load_log_file(fpath, dataset_root=dataset_root)
        records_by_file[fpath.name] = recs
        summaries[fpath.name] = summ
    return {"summaries": summaries, "records_by_file": records_by_file}
