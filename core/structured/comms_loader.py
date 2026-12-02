"""Structured Email and Slack loaders preserving canonical IDs and UTC timestamps (Division 2)."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from core.structured.schema import parse_utc_timestamp


@dataclass(frozen=True)
class AttachmentRef:
    """Reference to an email attachment file without duplicating semantic indexing."""

    filename: str
    relative_path: str
    exists: bool
    size_bytes: int | None


@dataclass(frozen=True)
class EmailRecord:
    """Structured corporate email record preserving original email_id and thread_id."""

    email_id: str
    thread_id: str | None
    sender: str | None
    recipients: list[str]
    cc: list[str]
    subject: str | None
    body: str | None
    timestamp_raw: str | None
    timestamp_utc: str | None
    timestamp_status: str
    attachments: list[AttachmentRef]
    source_file: str
    record_index: int
    citation_locator: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SlackChannel:
    """Structured Slack channel metadata."""

    channel_id: str
    channel_name: str | None
    name: str | None
    created_at_raw: str | None
    created_at_utc: str | None
    created_at_status: str
    is_private: bool | None
    member_user_ids: list[str]
    message_count: int | None
    purpose: str | None
    topic: str | None


@dataclass(frozen=True)
class SlackUser:
    """Structured Slack user record preserving user_id and emp_id."""

    user_id: str
    emp_id: str | None
    name: str | None
    display_name: str | None
    email: str | None
    department: str | None
    role: str | None
    is_admin: bool | None


@dataclass(frozen=True)
class SlackMessage:
    """Structured Slack message preserving message_id, thread_ts, and relational checks."""

    message_id: str
    channel_id: str | None
    channel_name: str | None
    user_id: str | None
    emp_id: str | None
    timestamp_raw: str | None
    timestamp_utc: str | None
    timestamp_status: str
    thread_ts_raw: str | None
    thread_ts_utc: str | None
    thread_ts_status: str
    is_thread_reply: bool
    text: str | None
    channel_exists: bool
    user_exists: bool
    emp_id_matches_user: bool | None
    source_file: str
    record_index: int
    citation_locator: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x) for x in val if x is not None]
    return [str(val)]


def _rel_path(path: Path, dataset_root: Path | None) -> str:
    if dataset_root is not None:
        try:
            return path.resolve().relative_to(dataset_root.resolve()).as_posix()
        except ValueError:
            pass
    return path.name


def load_emails(
    emails_dir: str | Path,
    dataset_root: str | Path | None = None,
) -> dict[str, Any]:
    """Load emails.json and resolve attachment references under emails/attachments/."""
    base_dir = Path(emails_dir)
    emails_json = base_dir / "emails.json"
    if not emails_json.exists():
        raise FileNotFoundError(f"Email JSON file not found: {emails_json}")

    raw_data = json.loads(emails_json.read_text(encoding="utf-8-sig"))
    if not isinstance(raw_data, list):
        raise ValueError(f"Expected JSON array in {emails_json}, got {type(raw_data).__name__}")

    root_path = Path(dataset_root) if dataset_root is not None else None
    source_file = _rel_path(emails_json, root_path)
    attachments_dir = base_dir / "attachments"

    records: list[EmailRecord] = []
    seen_ids: Counter[str] = Counter()
    ts_statuses: Counter[str] = Counter()
    threads: set[str] = set()
    missing_attachments: list[str] = []

    for idx, item in enumerate(raw_data):
        if not isinstance(item, dict):
            raise ValueError(f"Expected email object at index {idx}, got {type(item).__name__}")
        email_id = str(item.get("email_id") or "")
        if not email_id:
            raise ValueError(f"Missing required email_id at index {idx}")
        seen_ids[email_id] += 1

        thread_id = item.get("thread_id")
        if thread_id:
            threads.add(str(thread_id))

        parsed_ts = parse_utc_timestamp(item.get("timestamp_utc"))
        ts_statuses[parsed_ts.status] += 1

        att_refs: list[AttachmentRef] = []
        resolved_att_root = attachments_dir.resolve()
        for fname in _as_str_list(item.get("attachments")):
            if "\x00" in fname:
                att_refs.append(
                    AttachmentRef(
                        filename=fname,
                        relative_path=f"<unsafe_path>:{fname}",
                        exists=False,
                        size_bytes=None,
                    )
                )
                missing_attachments.append(fname)
                continue
            try:
                att_path = (attachments_dir / fname).resolve()
                safe_subpath = att_path.is_relative_to(resolved_att_root)
                exists = safe_subpath and att_path.is_file()
            except (OSError, ValueError):
                att_path = attachments_dir
                safe_subpath = False
                exists = False
            if not exists:
                missing_attachments.append(fname)
            att_refs.append(
                AttachmentRef(
                    filename=fname,
                    relative_path=_rel_path(att_path, root_path) if safe_subpath else f"<unsafe_path>:{fname}",
                    exists=exists,
                    size_bytes=att_path.stat().st_size if exists else None,
                )
            )

        records.append(
            EmailRecord(
                email_id=email_id,
                thread_id=str(thread_id) if thread_id is not None else None,
                sender=item.get("sender"),
                recipients=_as_str_list(item.get("recipients")),
                cc=_as_str_list(item.get("cc")),
                subject=item.get("subject"),
                body=item.get("body"),
                timestamp_raw=parsed_ts.raw,
                timestamp_utc=parsed_ts.utc_iso,
                timestamp_status=parsed_ts.status,
                attachments=att_refs,
                source_file=source_file,
                record_index=idx,
                citation_locator=f"[EMAIL: {email_id}]",
            )
        )

    duplicate_ids = sorted(eid for eid, cnt in seen_ids.items() if cnt > 1)
    return {
        "emails": records,
        "summary": {
            "source_file": source_file,
            "record_count": len(records),
            "unique_email_ids": len(seen_ids),
            "duplicate_email_ids": duplicate_ids,
            "distinct_threads": len(threads),
            "timestamp_statuses": dict(sorted(ts_statuses.items())),
            "emails_with_attachments": sum(1 for r in records if r.attachments),
            "missing_attachment_files": sorted(set(missing_attachments)),
        },
    }


def load_slack(
    slack_dir: str | Path,
    dataset_root: str | Path | None = None,
) -> dict[str, Any]:
    """Load Slack channels, users, and messages while preserving missing thread_ts."""
    base_dir = Path(slack_dir)
    channels_path = base_dir / "channels.json"
    users_path = base_dir / "users.json"
    messages_path = base_dir / "messages.json"
    for req in (channels_path, users_path, messages_path):
        if not req.exists():
            raise FileNotFoundError(f"Required Slack file not found: {req}")

    root_path = Path(dataset_root) if dataset_root is not None else None
    raw_channels = json.loads(channels_path.read_text(encoding="utf-8-sig"))
    raw_users = json.loads(users_path.read_text(encoding="utf-8-sig"))
    raw_messages = json.loads(messages_path.read_text(encoding="utf-8-sig"))
    for name, payload in (("channels.json", raw_channels), ("users.json", raw_users), ("messages.json", raw_messages)):
        if not isinstance(payload, list):
            raise ValueError(f"Expected JSON array in {name}, got {type(payload).__name__}")

    channels: dict[str, SlackChannel] = {}
    for ch in raw_channels:
        cid = str(ch.get("channel_id") or "")
        if not cid:
            raise ValueError("Slack channel entry missing channel_id")
        cts = parse_utc_timestamp(ch.get("created_at"))
        channels[cid] = SlackChannel(
            channel_id=cid,
            channel_name=ch.get("channel_name"),
            name=ch.get("name"),
            created_at_raw=cts.raw,
            created_at_utc=cts.utc_iso,
            created_at_status=cts.status,
            is_private=ch.get("is_private"),
            member_user_ids=_as_str_list(ch.get("member_user_ids")),
            message_count=ch.get("message_count"),
            purpose=ch.get("purpose"),
            topic=ch.get("topic"),
        )

    users: dict[str, SlackUser] = {}
    for u in raw_users:
        uid = str(u.get("user_id") or "")
        if not uid:
            raise ValueError("Slack user entry missing user_id")
        users[uid] = SlackUser(
            user_id=uid,
            emp_id=u.get("emp_id"),
            name=u.get("name"),
            display_name=u.get("display_name"),
            email=u.get("email"),
            department=u.get("department"),
            role=u.get("role"),
            is_admin=u.get("is_admin"),
        )

    msg_source = _rel_path(messages_path, root_path)
    messages: list[SlackMessage] = []
    seen_msg_ids: Counter[str] = Counter()
    ts_statuses: Counter[str] = Counter()
    thread_ts_statuses: Counter[str] = Counter()
    missing_thread_ts_ids: list[str] = []
    unmatched_channel_msgs: list[str] = []
    unmatched_user_msgs: list[str] = []
    emp_mismatch_msgs: list[str] = []

    for idx, m in enumerate(raw_messages):
        if not isinstance(m, dict):
            raise ValueError(f"Expected Slack message object at index {idx}")
        mid = str(m.get("message_id") or "")
        if not mid:
            raise ValueError(f"Slack message missing message_id at index {idx}")
        seen_msg_ids[mid] += 1

        cid = m.get("channel_id")
        uid = m.get("user_id")
        emp_id = m.get("emp_id")

        ch_exists = cid in channels if cid is not None else False
        u_obj = users.get(str(uid)) if uid is not None else None
        u_exists = u_obj is not None
        if not ch_exists:
            unmatched_channel_msgs.append(mid)
        if not u_exists:
            unmatched_user_msgs.append(mid)

        emp_match: bool | None = None
        if u_obj is not None and emp_id is not None:
            emp_match = u_obj.emp_id == emp_id
            if not emp_match:
                emp_mismatch_msgs.append(mid)

        ts_parsed = parse_utc_timestamp(m.get("timestamp_utc"))
        tts_parsed = parse_utc_timestamp(m.get("thread_ts"))
        ts_statuses[ts_parsed.status] += 1
        thread_ts_statuses[tts_parsed.status] += 1
        if tts_parsed.status == "missing":
            missing_thread_ts_ids.append(mid)

        messages.append(
            SlackMessage(
                message_id=mid,
                channel_id=cid,
                channel_name=m.get("channel_name"),
                user_id=uid,
                emp_id=emp_id,
                timestamp_raw=ts_parsed.raw,
                timestamp_utc=ts_parsed.utc_iso,
                timestamp_status=ts_parsed.status,
                thread_ts_raw=tts_parsed.raw,
                thread_ts_utc=tts_parsed.utc_iso,
                thread_ts_status=tts_parsed.status,
                is_thread_reply=bool(m.get("is_thread_reply", False)),
                text=m.get("text"),
                channel_exists=ch_exists,
                user_exists=u_exists,
                emp_id_matches_user=emp_match,
                source_file=msg_source,
                record_index=idx,
                citation_locator=f"[SLACK: {mid}]",
            )
        )

    duplicate_msg_ids = sorted(mid for mid, cnt in seen_msg_ids.items() if cnt > 1)
    return {
        "channels": list(channels.values()),
        "users": list(users.values()),
        "messages": messages,
        "summary": {
            "channel_count": len(channels),
            "user_count": len(users),
            "users_with_emp_id": sum(1 for u in users.values() if u.emp_id),
            "message_count": len(messages),
            "unique_message_ids": len(seen_msg_ids),
            "duplicate_message_ids": duplicate_msg_ids,
            "timestamp_statuses": dict(sorted(ts_statuses.items())),
            "thread_ts_statuses": dict(sorted(thread_ts_statuses.items())),
            "missing_thread_ts_message_ids": missing_thread_ts_ids,
            "unmatched_channel_messages": unmatched_channel_msgs,
            "unmatched_user_messages": unmatched_user_msgs,
            "emp_id_mismatch_messages": emp_mismatch_msgs,
        },
    }
