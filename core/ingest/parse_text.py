"""Parsers for Markdown, plain text, emails.json (with attachments), and Slack exports."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.ingest.exceptions import DocumentParseError, UnsupportedFormatError
from core.ingest.parse_docx import DocxSection, parse_docx
from core.ingest.parse_pdf import PDFPage, parse_pdf

_MULTI_BLANK_LINE_RE = re.compile(r"\n{3,}")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SETEXT_UNDERLINE_RE = re.compile(r"^\s*(=+|-+)\s*$")
_DIVIDER_RE = re.compile(r"^\s*[-=_*]{3,}\s*$")
_NUMERIC_TS_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SLACK_MENTION_RE = re.compile(r"<@([A-Za-z0-9_.-]+)(?:\|([^>]+))?>")


class TextSection(BaseModel):
    """Extracted section for Markdown or plain-text files."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    source_path: Path
    section_index: int = Field(ge=1)
    total_sections: int = Field(ge=1)
    heading: str = ""
    heading_level: int = Field(default=0, ge=0)
    heading_path: list[str] = Field(default_factory=list)
    locator: str = ""
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class EmailRecord(BaseModel):
    """Normalized email record extracted from emails.json."""

    model_config = ConfigDict(frozen=True)

    source_type: Literal["EMAIL"] = "EMAIL"
    source_id: str
    source_path: Path
    source_ref: str
    locator: str = ""
    email_id: str
    sender: str = ""
    recipients: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    subject: str = ""
    timestamp: str
    body: str
    text: str
    attachments: list[str] = Field(default_factory=list)
    thread_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SlackMessage(BaseModel):
    """Normalized Slack message extracted from messages.json with UTC timestamp."""

    model_config = ConfigDict(frozen=True)

    source_type: Literal["SLACK"] = "SLACK"
    source_id: str
    source_path: Path
    source_ref: str
    locator: str = ""
    message_id: str
    channel_id: str = ""
    channel_name: str = ""
    user_id: str = ""
    user_name: str = ""
    timestamp: str
    ts_raw: str = ""
    thread_id: str | None = None
    is_thread_root: bool = False
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def _normalize_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    collapsed = _MULTI_BLANK_LINE_RE.sub("\n\n", "\n".join(lines))
    return collapsed.strip()


def _read_text_file(path: Path) -> str:
    if not path.exists():
        raise DocumentParseError(f"Text file does not exist: {path}")
    if not path.is_file():
        raise DocumentParseError(f"Text path is not a file: {path}")

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise DocumentParseError(f"Failed to read file '{path}': {exc}") from exc

    if b"\x00" in raw_bytes:
        raise DocumentParseError(f"File appears to be binary, not text: {path}")

    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue

    raise DocumentParseError(f"Unable to decode text file '{path}' as UTF-8 or CP1252")


def _build_text_sections(
    raw_sections: list[dict[str, Any]],
    *,
    source_id: str,
    resolved_path: Path,
    fmt: str,
    skip_empty: bool,
) -> list[TextSection]:
    if not raw_sections:
        return []

    filtered = [s for s in raw_sections if not skip_empty or s["text"]]
    if not filtered:
        return []

    total = len(filtered)
    results: list[TextSection] = []
    for idx, item in enumerate(filtered, start=1):
        heading = item["heading"]
        heading_level = item["heading_level"]
        heading_path = list(item["heading_path"])
        locator = item["locator"] or f"s{idx}"
        text = item["text"]
        results.append(
            TextSection(
                source_id=source_id,
                source_path=resolved_path,
                section_index=idx,
                total_sections=total,
                heading=heading,
                heading_level=heading_level,
                heading_path=heading_path,
                locator=locator,
                text=text,
                metadata={
                    "format": fmt,
                    "section_index": idx,
                    "total_sections": total,
                    "heading": heading,
                    "heading_level": heading_level,
                    "heading_path": heading_path,
                    "locator": locator,
                },
            )
        )
    return results


def parse_markdown(
    md_path: Path | str,
    *,
    source_id: str | None = None,
    skip_empty: bool = False,
) -> list[TextSection]:
    """Parse a Markdown file into sections split by ATX headings (locator = section heading)."""
    path = Path(md_path)
    content = _read_text_file(path)
    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    heading_stack: list[tuple[int, str]] = []
    raw_sections: list[dict[str, Any]] = []
    current_heading = ""
    current_level = 0
    current_path: list[str] = []
    buffer: list[str] = []
    has_body_content = False
    active_fence: str | None = None

    def flush(*, force_heading_only: bool) -> None:
        nonlocal buffer, has_body_content
        body_text = _normalize_text("\n".join(buffer))
        if has_body_content or (force_heading_only and current_heading and not skip_empty):
            raw_sections.append(
                {
                    "heading": current_heading,
                    "heading_level": current_level,
                    "heading_path": list(current_path),
                    "locator": current_heading,
                    "text": body_text,
                }
            )
        buffer = []
        has_body_content = False

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if active_fence is None:
                active_fence = marker[0]
            elif marker[0] == active_fence:
                active_fence = None
            buffer.append(line)
            has_body_content = True
            continue

        if active_fence is None:
            heading_match = _ATX_HEADING_RE.match(line)
            if heading_match:
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                is_sibling_or_shallower = current_level > 0 and level <= current_level
                flush(force_heading_only=is_sibling_or_shallower)

                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))

                current_heading = title
                current_level = level
                current_path = [h for _, h in heading_stack]
                buffer = [line.strip()]
                has_body_content = False
                continue

        if line.strip():
            has_body_content = True
        buffer.append(line)

    flush(force_heading_only=True)

    return _build_text_sections(
        raw_sections,
        source_id=effective_source_id,
        resolved_path=resolved_path,
        fmt="markdown",
        skip_empty=skip_empty,
    )


def parse_text_file(
    txt_path: Path | str,
    *,
    source_id: str | None = None,
    skip_empty: bool = False,
) -> list[TextSection]:
    """Parse a plain-text file into clean sections (supporting Setext headings and dividers)."""
    path = Path(txt_path)
    content = _read_text_file(path)
    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    heading_stack: list[tuple[int, str]] = []
    raw_sections: list[dict[str, Any]] = []
    current_heading = ""
    current_level = 0
    current_path: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        body_text = _normalize_text("\n".join(buffer))
        if body_text:
            raw_sections.append(
                {
                    "heading": current_heading,
                    "heading_level": current_level,
                    "heading_path": list(current_path),
                    "locator": current_heading,
                    "text": body_text,
                }
            )
        buffer = []

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        next_line = lines[idx + 1] if idx + 1 < len(lines) else None

        # Setext heading: non-empty title line followed immediately by ===== or -----
        if (
            next_line is not None
            and line.strip()
            and not _DIVIDER_RE.match(line)
            and _SETEXT_UNDERLINE_RE.match(next_line)
        ):
            underline_char = next_line.strip()[0]
            level = 1 if underline_char == "=" else 2
            title = line.strip()
            flush()

            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))

            current_heading = title
            current_level = level
            current_path = [h for _, h in heading_stack]
            buffer = [title]
            idx += 2
            continue

        # Explicit horizontal divider separating plain-text sections
        if _DIVIDER_RE.match(line) and (idx == 0 or not lines[idx - 1].strip()):
            flush()
            current_heading = ""
            current_level = 0
            current_path = []
            heading_stack.clear()
            idx += 1
            continue

        buffer.append(line)
        idx += 1

    flush()

    return _build_text_sections(
        raw_sections,
        source_id=effective_source_id,
        resolved_path=resolved_path,
        fmt="text",
        skip_empty=skip_empty,
    )


def _parse_timestamp_datetime(value: Any) -> datetime:
    """Parse common timestamp representations into a timezone-aware UTC datetime."""
    if value is None or isinstance(value, bool):
        raise DocumentParseError(f"Missing or invalid timestamp value: {value!r}")

    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            raise DocumentParseError(f"Invalid numeric timestamp: {value!r}")
        epoch = float(value)
        if abs(epoch) > 1e11:
            epoch /= 1000.0
        try:
            return datetime.fromtimestamp(epoch, tz=UTC)
        except (OSError, OverflowError, ValueError) as exc:
            raise DocumentParseError(f"Numeric timestamp out of range: {value!r}") from exc

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise DocumentParseError("Timestamp string must not be empty")

        if _NUMERIC_TS_RE.match(raw):
            return _parse_timestamp_datetime(float(raw))

        # ISO-8601 (handles 'Z', '+00:00', offsets, or naive YYYY-MM-DD[THH:MM:SS])
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except ValueError:
            pass

        # RFC 2822 email Date header format (e.g. "Mon, 15 Mar 2026 14:30:00 -0400")
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except (TypeError, ValueError):
            pass

        raise DocumentParseError(f"Unparseable timestamp string: {raw!r}")

    raise DocumentParseError(f"Unsupported timestamp type {type(value).__name__}: {value!r}")


def normalize_utc_timestamp(value: Any) -> str:
    """Convert a timestamp (ISO-8601, RFC 2822, or Unix/Slack epoch) to strict UTC ISO-8601."""
    dt = _parse_timestamp_datetime(value)
    return dt.isoformat().replace("+00:00", "Z")


def _first_present(mapping: dict[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _load_json_records(path: Path, wrapper_keys: Sequence[str]) -> Any:
    if not path.exists():
        raise DocumentParseError(f"JSON file does not exist: {path}")
    if not path.is_file():
        raise DocumentParseError(f"JSON path is not a file: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise DocumentParseError(f"Failed to read JSON file '{path}': {exc}") from exc

    stripped = raw_text.strip()
    if not stripped:
        return []

    if path.suffix.lower() == ".jsonl":
        items: list[Any] = []
        for line_no, line in enumerate(raw_text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise DocumentParseError(
                    f"Invalid JSONL at line {line_no} in '{path}': {exc}"
                ) from exc
        return items

    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise DocumentParseError(f"Invalid JSON in '{path}': {exc}") from exc

    if isinstance(data, dict):
        for key in wrapper_keys:
            if key in data and isinstance(data[key], list):
                return data[key]
    return data


def _format_address(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        name = str(_first_present(value, ("name", "display_name")) or "").strip()
        addr = str(_first_present(value, ("email", "address", "addr")) or "").strip()
        if name and addr:
            return f"{name} <{addr}>"
        return addr or name
    return str(value).strip()


def _format_address_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [part.strip() for part in re.split(r"[,;]", value) if part.strip()]
        return parts
    if isinstance(value, list):
        return [item for item in (_format_address(entry) for entry in value) if item]
    if isinstance(value, dict):
        formatted = _format_address(value)
        return [formatted] if formatted else []
    return [str(value).strip()] if str(value).strip() else []


def _extract_email_body(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _normalize_text(value)
    if isinstance(value, dict):
        for key in ("plain", "text", "body", "content", "html"):
            if key in value and isinstance(value[key], str):
                return _normalize_text(value[key])
    return _normalize_text(str(value))


def _extract_attachments(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list):
        return []
    attachments: list[str] = []
    for entry in value:
        if isinstance(entry, str) and entry.strip():
            attachments.append(entry.strip())
        elif isinstance(entry, dict):
            path_val = _first_present(
                entry, ("path", "file_path", "filepath", "filename", "name", "file")
            )
            if path_val is not None and str(path_val).strip():
                attachments.append(str(path_val).strip())
    return attachments


def parse_emails(
    emails_path: Path | str,
    *,
    source_id: str | None = None,
) -> list[EmailRecord]:
    """Defensively parse emails.json into normalized EmailRecord objects with UTC timestamps."""
    path = Path(emails_path)
    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    loaded = _load_json_records(resolved_path, ("emails", "messages", "items", "data", "records"))
    if isinstance(loaded, dict):
        # Single email object at root
        raw_items: list[Any] = [loaded] if loaded else []
    elif isinstance(loaded, list):
        raw_items = loaded
    else:
        raise DocumentParseError(
            f"Expected list or object at root of emails file '{path}', got {type(loaded).__name__}"
        )

    records: list[EmailRecord] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise DocumentParseError(f"Expected dict for email entry #{idx} in '{path}'")

        raw_id = _first_present(item, ("email_id", "id", "message_id", "msg_id", "uid"))
        email_id = str(raw_id).strip() if raw_id is not None else ""
        if not email_id:
            raise DocumentParseError(f"Email entry #{idx} in '{path}' is missing an email_id/id")

        raw_ts = _first_present(
            item,
            ("timestamp", "timestamp_utc", "date", "sent_at", "created_at", "received_at", "time"),
        )
        utc_ts = normalize_utc_timestamp(raw_ts)

        sender = _format_address(
            _first_present(item, ("sender", "from", "from_address", "from_email", "author"))
        )
        recipients = _format_address_list(
            _first_present(item, ("recipients", "to", "to_addresses", "to_emails"))
        )
        cc_list = _format_address_list(_first_present(item, ("cc", "cc_addresses", "cc_emails")))
        subject = str(_first_present(item, ("subject", "title")) or "").strip()
        body = _extract_email_body(
            _first_present(item, ("body", "text", "content", "body_text", "plain_text", "message"))
        )
        attachments = _extract_attachments(
            _first_present(item, ("attachments", "attachment_paths", "files"))
        )
        raw_thread_id = _first_present(item, ("thread_id", "conversation_id", "in_reply_to"))
        thread_id = str(raw_thread_id).strip() if raw_thread_id is not None else None
        if thread_id == "":
            thread_id = None

        header_lines: list[str] = []
        if subject:
            header_lines.append(f"Subject: {subject}")
        if sender:
            header_lines.append(f"From: {sender}")
        if recipients:
            header_lines.append(f"To: {', '.join(recipients)}")
        if cc_list:
            header_lines.append(f"Cc: {', '.join(cc_list)}")
        header_lines.append(f"Date: {utc_ts}")
        if attachments:
            header_lines.append(f"Attachments: {', '.join(attachments)}")

        header_block = "\n".join(header_lines)
        full_text = f"{header_block}\n\n{body}".strip() if body else header_block

        metadata: dict[str, Any] = {
            "source_type": "EMAIL",
            "source_ref": email_id,
            "locator": "",
            "email_id": email_id,
            "sender": sender,
            "recipients": recipients,
            "cc": cc_list,
            "subject": subject,
            "timestamp": utc_ts,
            "attachments": attachments,
        }
        if thread_id:
            metadata["thread_id"] = thread_id

        records.append(
            EmailRecord(
                source_id=effective_source_id,
                source_path=resolved_path,
                source_ref=email_id,
                locator="",
                email_id=email_id,
                sender=sender,
                recipients=recipients,
                cc=cc_list,
                subject=subject,
                timestamp=utc_ts,
                body=body,
                text=full_text,
                attachments=attachments,
                thread_id=thread_id,
                metadata=metadata,
            )
        )

    return records


def resolve_email_attachment_path(
    attachment: str,
    *,
    emails_path: Path | None = None,
    attachments_dir: Path | None = None,
    email_id: str | None = None,
) -> Path | None:
    """Resolve an email attachment reference to an existing file on disk if present."""
    candidate_rel = Path(attachment)
    if candidate_rel.is_absolute() and candidate_rel.is_file():
        return candidate_rel.resolve()

    search_roots: list[Path] = []
    if attachments_dir is not None:
        base_att = Path(attachments_dir)
        search_roots.append(base_att / candidate_rel)
        search_roots.append(base_att / candidate_rel.name)
        if email_id:
            search_roots.append(base_att / email_id / candidate_rel.name)

    if emails_path is not None:
        email_dir = Path(emails_path).resolve().parent
        search_roots.append(email_dir / "attachments" / candidate_rel)
        search_roots.append(email_dir / "attachments" / candidate_rel.name)
        if email_id:
            search_roots.append(email_dir / "attachments" / email_id / candidate_rel.name)
        search_roots.append(email_dir / candidate_rel)

    for candidate in search_roots:
        if candidate.exists() and candidate.is_file():
            return candidate.resolve()
    return None


def parse_attachment_file(
    attachment_path: Path | str,
    *,
    email: EmailRecord | None = None,
    parent_email_id: str | None = None,
    source_id: str | None = None,
) -> list[PDFPage | DocxSection | TextSection]:
    """Route a single email attachment through the matching document parser with parent metadata."""
    path = Path(attachment_path)
    if not path.exists():
        raise DocumentParseError(f"Email attachment file does not exist: {path}")
    if not path.is_file():
        raise DocumentParseError(f"Email attachment path is not a file: {path}")

    resolved = path.resolve()
    effective_source_id = source_id or path.name
    ext = resolved.suffix.lower()

    parsed: list[PDFPage | DocxSection | TextSection]
    if ext == ".pdf":
        parsed = list(parse_pdf(resolved, source_id=effective_source_id))
    elif ext == ".docx":
        parsed = list(parse_docx(resolved, source_id=effective_source_id))
    elif ext in {".md", ".markdown"}:
        parsed = list(parse_markdown(resolved, source_id=effective_source_id))
    elif ext == ".txt":
        parsed = list(parse_text_file(resolved, source_id=effective_source_id))
    else:
        raise UnsupportedFormatError(f"Unsupported email attachment format '{ext}': {path}")

    effective_email_id = parent_email_id or (email.email_id if email is not None else "")
    extra_meta: dict[str, Any] = {
        "is_email_attachment": True,
        "attachment_filename": resolved.name,
    }
    if effective_email_id:
        extra_meta["parent_email_id"] = effective_email_id
        extra_meta["email_id"] = effective_email_id
    if email is not None:
        if email.subject:
            extra_meta["email_subject"] = email.subject
        if email.sender:
            extra_meta["email_sender"] = email.sender
        if email.timestamp:
            extra_meta["email_timestamp"] = email.timestamp

    return [
        item.model_copy(update={"metadata": {**item.metadata, **extra_meta}})
        for item in parsed
    ]


def parse_email_attachments(
    emails: Sequence[EmailRecord],
    *,
    emails_path: Path | str | None = None,
    attachments_dir: Path | str | None = None,
    raw_root: Path | str | None = None,
    ignore_unsupported: bool = False,
    skip_missing: bool = False,
) -> list[PDFPage | DocxSection | TextSection]:
    """Parse attachments referenced by EmailRecords, attaching parent email_id metadata."""
    resolved_emails_path = Path(emails_path).resolve() if emails_path is not None else None
    resolved_att_dir = Path(attachments_dir).resolve() if attachments_dir is not None else None
    resolved_raw_root = Path(raw_root).resolve() if raw_root is not None else None

    results: list[PDFPage | DocxSection | TextSection] = []
    for email in emails:
        email_file_ref = resolved_emails_path or email.source_path
        for attachment_ref in email.attachments:
            resolved_file = resolve_email_attachment_path(
                attachment_ref,
                emails_path=email_file_ref,
                attachments_dir=resolved_att_dir,
                email_id=email.email_id,
            )
            if resolved_file is None:
                if skip_missing:
                    continue
                raise DocumentParseError(
                    f"Attachment '{attachment_ref}' for email '{email.email_id}' was not found"
                )

            if resolved_raw_root is not None:
                try:
                    att_source_id = resolved_file.relative_to(resolved_raw_root).as_posix()
                except ValueError:
                    att_source_id = resolved_file.name
            else:
                att_source_id = resolved_file.name

            try:
                parsed_units = parse_attachment_file(
                    resolved_file,
                    email=email,
                    source_id=att_source_id,
                )
            except UnsupportedFormatError:
                if ignore_unsupported:
                    continue
                raise

            results.extend(parsed_units)

    return results


def _load_slack_channels(channels_path: Path | None) -> dict[str, str]:
    """Load optional channels.json into {channel_id: channel_name}."""
    if channels_path is None or not channels_path.exists():
        return {}

    loaded = _load_json_records(channels_path, ("channels", "items", "data"))
    channel_map: dict[str, str] = {}

    if isinstance(loaded, dict):
        for ch_id, value in loaded.items():
            if isinstance(value, str):
                channel_map[str(ch_id)] = value.lstrip("#")
            elif isinstance(value, dict):
                name = str(_first_present(value, ("name", "channel_name")) or ch_id).lstrip("#")
                channel_map[str(ch_id)] = name
        return channel_map

    if isinstance(loaded, list):
        for entry in loaded:
            if not isinstance(entry, dict):
                continue
            ch_id = _first_present(entry, ("id", "channel_id"))
            name = _first_present(entry, ("name", "channel_name"))
            if ch_id is not None and name is not None:
                channel_map[str(ch_id)] = str(name).lstrip("#")
    return channel_map


def _load_slack_users(users_path: Path | None) -> dict[str, str]:
    """Load optional users.json into {user_id: display_name}."""
    if users_path is None or not users_path.exists():
        return {}

    loaded = _load_json_records(users_path, ("users", "members", "items", "data"))
    user_map: dict[str, str] = {}

    def _extract_name(obj: dict[str, Any], fallback: str) -> str:
        profile = obj.get("profile") if isinstance(obj.get("profile"), dict) else {}
        candidate = _first_present(
            obj, ("real_name", "display_name", "name", "username")
        ) or _first_present(profile, ("display_name", "real_name", "display_name_normalized"))
        return str(candidate).strip() if candidate else fallback

    if isinstance(loaded, dict):
        for uid, value in loaded.items():
            if isinstance(value, str):
                user_map[str(uid)] = value.strip()
            elif isinstance(value, dict):
                user_map[str(uid)] = _extract_name(value, str(uid))
        return user_map

    if isinstance(loaded, list):
        for entry in loaded:
            if not isinstance(entry, dict):
                continue
            uid = _first_present(entry, ("id", "user_id"))
            if uid is not None:
                user_map[str(uid)] = _extract_name(entry, str(uid))
    return user_map


def _resolve_slack_mentions(text: str, user_map: dict[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        uid = match.group(1)
        label = match.group(2)
        resolved = label or user_map.get(uid)
        return f"@{resolved}" if resolved else f"@{uid}"

    return _SLACK_MENTION_RE.sub(_replace, text)


def _extract_slack_raw_entries(
    path: Path,
) -> list[tuple[str | None, dict[str, Any]]]:
    """Extract (optional_outer_channel, message_dict) tuples from messages.json."""
    loaded = _load_json_records(path, ("messages", "items", "data", "records"))
    entries: list[tuple[str | None, dict[str, Any]]] = []

    if isinstance(loaded, list):
        for idx, item in enumerate(loaded):
            if not isinstance(item, dict):
                raise DocumentParseError(f"Expected dict for Slack message #{idx} in '{path}'")
            entries.append((None, item))
        return entries

    if isinstance(loaded, dict):
        # Channel-keyed dict: {"general": [msg, ...], "C01": [msg, ...]}
        for key, value in loaded.items():
            if isinstance(value, list):
                for idx, item in enumerate(value):
                    if not isinstance(item, dict):
                        raise DocumentParseError(
                            f"Expected dict for Slack message #{idx} in channel '{key}' of '{path}'"
                        )
                    entries.append((str(key), item))
        return entries

    raise DocumentParseError(
        f"Expected list or channel mapping in Slack file '{path}', got {type(loaded).__name__}"
    )


def parse_slack_messages(
    messages_path: Path | str,
    *,
    source_id: str | None = None,
    channels_path: Path | str | None = None,
    users_path: Path | str | None = None,
) -> list[SlackMessage]:
    """Defensively parse Slack messages.json (plus optional channels.json / users.json).

    Normalizes timestamps to strict UTC ISO-8601, preserves channel/thread chronological
    ordering, and sets ``source_type="SLACK"``, ``source_ref=<message_id>``, ``locator=""``.
    """
    path = Path(messages_path)
    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    resolved_channels = (
        Path(channels_path).resolve()
        if channels_path is not None
        else resolved_path.parent / "channels.json"
    )
    resolved_users = (
        Path(users_path).resolve()
        if users_path is not None
        else resolved_path.parent / "users.json"
    )
    channel_map = _load_slack_channels(resolved_channels)
    user_map = _load_slack_users(resolved_users)

    raw_entries = _extract_slack_raw_entries(resolved_path)

    parsed_rows: list[dict[str, Any]] = []
    for orig_idx, (outer_channel, item) in enumerate(raw_entries):
        raw_channel = _first_present(item, ("channel_id", "channel", "channel_name"))
        channel_token = str(raw_channel).strip() if raw_channel is not None else ""
        if not channel_token and outer_channel:
            channel_token = outer_channel.strip()
        channel_token_clean = channel_token.lstrip("#")

        if channel_token_clean in channel_map:
            channel_id = channel_token_clean
            channel_name = channel_map[channel_token_clean]
        else:
            channel_id = channel_token_clean
            channel_name = channel_token_clean

        raw_ts_val = _first_present(
            item, ("timestamp", "timestamp_utc", "ts", "created_at", "date", "sent_at")
        )
        dt = _parse_timestamp_datetime(raw_ts_val)
        utc_ts = dt.isoformat().replace("+00:00", "Z")
        ts_raw = str(item.get("ts") if item.get("ts") is not None else raw_ts_val).strip()

        raw_msg_id = _first_present(item, ("message_id", "id", "client_msg_id", "msg_id"))
        if raw_msg_id is not None and str(raw_msg_id).strip():
            message_id = str(raw_msg_id).strip()
        elif ts_raw:
            message_id = f"{channel_id}:{ts_raw}" if channel_id else ts_raw
        else:
            raise DocumentParseError(
                f"Slack message #{orig_idx} in '{path}' is missing message_id/id/ts"
            )

        raw_user = _first_present(item, ("user_id", "user", "sender", "author", "username"))
        user_id = ""
        user_name = ""
        if isinstance(raw_user, dict):
            user_id = str(_first_present(raw_user, ("id", "user_id")) or "").strip()
            user_name = str(
                _first_present(raw_user, ("real_name", "display_name", "name", "username"))
                or ""
            ).strip()
        elif raw_user is not None:
            user_token = str(raw_user).strip()
            if user_token in user_map:
                user_id = user_token
                user_name = user_map[user_token]
            else:
                user_id = user_token
                user_name = user_token

        if not user_name and isinstance(item.get("user_profile"), dict):
            profile = item["user_profile"]
            user_name = str(
                _first_present(profile, ("display_name", "real_name", "name")) or ""
            ).strip()
        if user_id in user_map and (not user_name or user_name == user_id):
            user_name = user_map[user_id]

        raw_thread = _first_present(item, ("thread_ts", "thread_id", "parent_id"))
        thread_id = str(raw_thread).strip() if raw_thread is not None else None
        if thread_id == "":
            thread_id = None

        raw_text = str(
            _first_present(item, ("text", "body", "content", "message")) or ""
        )
        cleaned_text = _normalize_text(_resolve_slack_mentions(raw_text, user_map))

        parsed_rows.append(
            {
                "orig_idx": orig_idx,
                "dt": dt,
                "utc_ts": utc_ts,
                "ts_raw": ts_raw,
                "message_id": message_id,
                "channel_id": channel_id,
                "channel_name": channel_name,
                "user_id": user_id,
                "user_name": user_name,
                "thread_id": thread_id,
                "text": cleaned_text,
                "raw_item": item,
            }
        )

    # Identify thread roots (explicit thread_id == ts_raw/message_id or referenced by replies)
    referenced_threads_by_channel: dict[str, set[str]] = {}
    thread_start_dt: dict[tuple[str, str], datetime] = {}
    for row in parsed_rows:
        ch_key = row["channel_id"] or row["channel_name"]
        tid = row["thread_id"]
        if tid:
            referenced_threads_by_channel.setdefault(ch_key, set()).add(tid)
            key = (ch_key, tid)
            if key not in thread_start_dt or row["dt"] < thread_start_dt[key]:
                thread_start_dt[key] = row["dt"]

    for row in parsed_rows:
        ch_key = row["channel_id"] or row["channel_name"]
        ch_threads = referenced_threads_by_channel.get(ch_key, set())
        tid = row["thread_id"]
        is_root = False
        effective_tid = tid

        if tid and ((row["ts_raw"] and tid == row["ts_raw"]) or tid == row["message_id"]):
            is_root = True
        elif not tid and (
            (row["ts_raw"] and row["ts_raw"] in ch_threads) or row["message_id"] in ch_threads
        ):
            is_root = True
            effective_tid = (
                row["ts_raw"]
                if row["ts_raw"] and row["ts_raw"] in ch_threads
                else row["message_id"]
            )

        row["is_thread_root"] = is_root
        row["effective_tid"] = effective_tid
        if effective_tid:
            key = (ch_key, effective_tid)
            if key not in thread_start_dt or row["dt"] < thread_start_dt[key]:
                thread_start_dt[key] = row["dt"]

    def _sort_key(row: dict[str, Any]) -> tuple[str, datetime, int, datetime, int]:
        ch_key = row["channel_id"] or row["channel_name"]
        eff_tid = row["effective_tid"]
        if eff_tid:
            group_dt = thread_start_dt[(ch_key, eff_tid)]
            # Keep thread root before replies even if timestamps tie
            role_rank = 0 if row["is_thread_root"] else 1
        else:
            group_dt = row["dt"]
            role_rank = 0
        return (ch_key, group_dt, role_rank, row["dt"], row["orig_idx"])

    parsed_rows.sort(key=_sort_key)

    messages: list[SlackMessage] = []
    for row in parsed_rows:
        item = row["raw_item"]
        metadata: dict[str, Any] = {
            "source_type": "SLACK",
            "source_ref": row["message_id"],
            "locator": "",
            "message_id": row["message_id"],
            "channel_id": row["channel_id"],
            "channel_name": row["channel_name"],
            "user_id": row["user_id"],
            "user_name": row["user_name"],
            "timestamp": row["utc_ts"],
            "is_thread_root": row["is_thread_root"],
        }
        if row["effective_tid"]:
            metadata["thread_id"] = row["effective_tid"]
        if "reactions" in item and item["reactions"]:
            metadata["reactions"] = item["reactions"]

        messages.append(
            SlackMessage(
                source_id=effective_source_id,
                source_path=resolved_path,
                source_ref=row["message_id"],
                locator="",
                message_id=row["message_id"],
                channel_id=row["channel_id"],
                channel_name=row["channel_name"],
                user_id=row["user_id"],
                user_name=row["user_name"],
                timestamp=row["utc_ts"],
                ts_raw=row["ts_raw"],
                thread_id=row["effective_tid"],
                is_thread_root=row["is_thread_root"],
                text=row["text"],
                metadata=metadata,
            )
        )

    return messages
