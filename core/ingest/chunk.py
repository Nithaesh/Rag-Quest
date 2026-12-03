"""Boundary-safe token chunking for PDF, DOCX, Markdown/text, emails, and Slack."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.ingest.config import RetrievalSettings, load_retrieval_settings
from core.ingest.exceptions import ChunkingError
from core.ingest.parse_docx import DocxSection
from core.ingest.parse_pdf import PDFPage
from core.ingest.parse_text import EmailRecord, SlackMessage, TextSection

_TOKEN_RE = re.compile(r"\w+|[^\w\s]")
_NON_WS_SPAN_RE = re.compile(r"\S+")


class Chunk(BaseModel):
    """Boundary-safe text chunk ready for embedding and hybrid retrieval indexing."""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    source_type: str
    source_id: str
    source_path: Path
    source_ref: str
    locator: str = ""
    chunk_index: int = Field(ge=0)
    text: str
    token_count: int = Field(ge=0)
    timestamp: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class _TokenSpan:
    start: int
    end: int
    token_count: int


def count_tokens(text: str) -> int:
    """Count tokens deterministically without requiring network model downloads."""
    if not text:
        return 0
    return len(_TOKEN_RE.findall(text))


def _make_chunk_id(
    *,
    source_type: str,
    source_id: str,
    source_ref: str,
    locator: str,
    unit_key: str,
    chunk_index: int,
) -> str:
    raw = f"{source_type}|{source_id}|{source_ref}|{locator}|{unit_key}|{chunk_index}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _extract_unit_spans(text: str, max_tokens: int) -> list[_TokenSpan]:
    """Break text into non-whitespace character spans each bounded by max_tokens."""
    spans: list[_TokenSpan] = []
    for match in _NON_WS_SPAN_RE.finditer(text):
        word_start, word_end = match.start(), match.end()
        word = match.group(0)
        sub_tokens = list(_TOKEN_RE.finditer(word))
        if len(sub_tokens) <= max_tokens:
            spans.append(
                _TokenSpan(
                    start=word_start,
                    end=word_end,
                    token_count=max(1, len(sub_tokens)),
                )
            )
        else:
            # Split unusually long contiguous tokens (e.g. hashes/URLs) cleanly.
            for idx in range(0, len(sub_tokens), max_tokens):
                group = sub_tokens[idx : idx + max_tokens]
                spans.append(
                    _TokenSpan(
                        start=word_start + group[0].start(),
                        end=word_start + group[-1].end(),
                        token_count=len(group),
                    )
                )
    return spans


def split_text_with_overlap(
    text: str,
    *,
    chunk_size_tokens: int,
    chunk_overlap_tokens: int,
) -> list[str]:
    """Split a single text unit into overlapping chunks bounded by chunk_size_tokens."""
    if chunk_size_tokens < 1:
        raise ChunkingError("chunk_size_tokens must be >= 1")
    if chunk_overlap_tokens < 0 or chunk_overlap_tokens >= chunk_size_tokens:
        raise ChunkingError(
            "chunk_overlap_tokens must be >= 0 and strictly less than chunk_size_tokens"
        )

    cleaned = text.strip()
    if not cleaned:
        return []

    if count_tokens(cleaned) <= chunk_size_tokens:
        return [cleaned]

    units = _extract_unit_spans(cleaned, max_tokens=chunk_size_tokens)
    if not units:
        return []

    chunks: list[str] = []
    start_idx = 0
    total_units = len(units)

    while start_idx < total_units:
        end_idx = start_idx
        acc_tokens = 0
        while end_idx < total_units:
            next_cost = units[end_idx].token_count
            if end_idx > start_idx and acc_tokens + next_cost > chunk_size_tokens:
                break
            acc_tokens += next_cost
            end_idx += 1

        chunk_str = cleaned[units[start_idx].start : units[end_idx - 1].end].strip()
        if chunk_str:
            chunks.append(chunk_str)

        if end_idx >= total_units:
            break

        if chunk_overlap_tokens == 0:
            start_idx = end_idx
            continue

        overlap_acc = 0
        back_idx = end_idx
        while back_idx > start_idx + 1 and overlap_acc < chunk_overlap_tokens:
            back_idx -= 1
            overlap_acc += units[back_idx].token_count

        start_idx = max(start_idx + 1, back_idx)

    return chunks


def _chunk_single_unit(
    *,
    text: str,
    source_type: str,
    source_id: str,
    source_path: Path,
    source_ref: str,
    locator: str,
    unit_key: str,
    timestamp: str | None,
    base_metadata: dict[str, Any],
    settings: RetrievalSettings,
) -> list[Chunk]:
    pieces = split_text_with_overlap(
        text,
        chunk_size_tokens=settings.chunk_size_tokens,
        chunk_overlap_tokens=settings.chunk_overlap_tokens,
    )
    if not pieces:
        return []

    total_pieces = len(pieces)
    if source_type.upper() in {"DOC", "PDF", "DOCX", "MARKDOWN", "TEXT", "MD", "TXT"} and locator:
        from core.agents.tool_models import sanitize_doc_locator

        locator = sanitize_doc_locator(locator)
    results: list[Chunk] = []
    for chunk_idx, piece in enumerate(pieces):
        chunk_id = _make_chunk_id(
            source_type=source_type,
            source_id=source_id,
            source_ref=source_ref,
            locator=locator,
            unit_key=unit_key,
            chunk_index=chunk_idx,
        )
        metadata = {
            **base_metadata,
            "source_type": source_type,
            "source_id": source_id,
            "source_ref": source_ref,
            "locator": locator,
            "chunk_index": chunk_idx,
            "total_chunks_in_unit": total_pieces,
        }
        results.append(
            Chunk(
                chunk_id=chunk_id,
                source_type=source_type,
                source_id=source_id,
                source_path=source_path,
                source_ref=source_ref,
                locator=locator,
                chunk_index=chunk_idx,
                text=piece,
                token_count=count_tokens(piece),
                timestamp=timestamp,
                metadata=metadata,
            )
        )
    return results


def chunk_pdf_pages(
    pages: Sequence[PDFPage],
    settings: RetrievalSettings | None = None,
) -> list[Chunk]:
    """Chunk PDFPage items strictly page-by-page without merging across pages."""
    cfg = settings or load_retrieval_settings()
    chunks: list[Chunk] = []
    for page in pages:
        if not page.text.strip():
            continue
        email_ts = page.metadata.get("email_timestamp")
        chunks.extend(
            _chunk_single_unit(
                text=page.text,
                source_type="PDF",
                source_id=page.source_id,
                source_path=page.source_path,
                source_ref=page.source_id,
                locator=page.locator,
                unit_key=f"page-{page.page_number}",
                timestamp=str(email_ts) if email_ts else None,
                base_metadata=dict(page.metadata),
                settings=cfg,
            )
        )
    return chunks


def chunk_docx_sections(
    sections: Sequence[DocxSection],
    settings: RetrievalSettings | None = None,
) -> list[Chunk]:
    """Chunk DocxSection items strictly within each section without merging across headings."""
    cfg = settings or load_retrieval_settings()
    chunks: list[Chunk] = []
    for section in sections:
        if not section.text.strip():
            continue
        email_ts = section.metadata.get("email_timestamp")
        chunks.extend(
            _chunk_single_unit(
                text=section.text,
                source_type="DOCX",
                source_id=section.source_id,
                source_path=section.source_path,
                source_ref=section.source_id,
                locator=section.locator,
                unit_key=f"section-{section.section_index}",
                timestamp=str(email_ts) if email_ts else None,
                base_metadata=dict(section.metadata),
                settings=cfg,
            )
        )
    return chunks


def chunk_text_sections(
    sections: Sequence[TextSection],
    settings: RetrievalSettings | None = None,
    *,
    source_type: str | None = None,
) -> list[Chunk]:
    """Chunk TextSection items strictly within each section without merging across headings."""
    cfg = settings or load_retrieval_settings()
    chunks: list[Chunk] = []
    for section in sections:
        if not section.text.strip():
            continue
        fmt = str(section.metadata.get("format", "")).lower()
        resolved_type = source_type or ("MARKDOWN" if fmt == "markdown" else "TEXT")
        email_ts = section.metadata.get("email_timestamp")
        chunks.extend(
            _chunk_single_unit(
                text=section.text,
                source_type=resolved_type,
                source_id=section.source_id,
                source_path=section.source_path,
                source_ref=section.source_id,
                locator=section.locator,
                unit_key=f"section-{section.section_index}",
                timestamp=str(email_ts) if email_ts else None,
                base_metadata=dict(section.metadata),
                settings=cfg,
            )
        )
    return chunks


def chunk_emails(
    emails: Sequence[EmailRecord],
    settings: RetrievalSettings | None = None,
) -> list[Chunk]:
    """Chunk EmailRecord items strictly within a single email (never across two email_ids)."""
    cfg = settings or load_retrieval_settings()
    chunks: list[Chunk] = []
    for email in emails:
        if not email.text.strip():
            continue
        chunks.extend(
            _chunk_single_unit(
                text=email.text,
                source_type="EMAIL",
                source_id=email.source_id,
                source_path=email.source_path,
                source_ref=email.email_id,
                locator="",
                unit_key=f"email-{email.email_id}",
                timestamp=email.timestamp,
                base_metadata=dict(email.metadata),
                settings=cfg,
            )
        )
    return chunks


def _format_slack_line(msg: SlackMessage) -> str:
    author = msg.user_name or msg.user_id or "unknown"
    ch = msg.channel_name or msg.channel_id
    prefix = f"[#{ch} | {msg.timestamp}]" if ch else f"[{msg.timestamp}]"
    return f"{prefix} {author}: {msg.text}".strip()


def _slack_channel_key(msg: SlackMessage) -> str:
    return msg.channel_id or msg.channel_name or msg.source_id


def chunk_slack_messages(
    messages: Sequence[SlackMessage],
    settings: RetrievalSettings | None = None,
) -> list[Chunk]:
    """Build Slack chunks from anchor message ± slack_context_window in same channel/thread.

    Citation metadata (``source_ref``, ``message_id``, ``anchor_message_id``) is set
    strictly to the anchor message's ``message_id`` and never cites neighbour messages.
    """
    if not messages:
        return []

    cfg = settings or load_retrieval_settings()
    window = cfg.slack_context_window

    # Build per-channel streams while preserving chronological order within each stream.
    referenced_threads_by_ch: dict[str, set[str]] = {}
    for msg in messages:
        ch = _slack_channel_key(msg)
        if msg.thread_id:
            referenced_threads_by_ch.setdefault(ch, set()).add(msg.thread_id)

    top_level_streams: dict[str, list[tuple[int, SlackMessage]]] = {}
    thread_streams: dict[tuple[str, str], list[tuple[int, SlackMessage]]] = {}

    for idx, msg in enumerate(messages):
        ch = _slack_channel_key(msg)
        ch_threads = referenced_threads_by_ch.get(ch, set())
        tid = msg.thread_id
        is_root = msg.is_thread_root or (
            tid is not None and ((bool(msg.ts_raw) and tid == msg.ts_raw) or tid == msg.message_id)
        )
        if not tid and (
            (msg.ts_raw and msg.ts_raw in ch_threads) or msg.message_id in ch_threads
        ):
            tid = msg.ts_raw if msg.ts_raw in ch_threads else msg.message_id
            is_root = True

        if tid is None or is_root:
            top_level_streams.setdefault(ch, []).append((idx, msg))
        if tid is not None:
            thread_streams.setdefault((ch, tid), []).append((idx, msg))

    def _sort_stream(items: list[tuple[int, SlackMessage]]) -> list[SlackMessage]:
        sorted_items = sorted(
            items,
            key=lambda pair: (pair[1].timestamp, pair[1].ts_raw, pair[0]),
        )
        return [pair[1] for pair in sorted_items]

    sorted_top_level: dict[str, list[SlackMessage]] = {
        ch: _sort_stream(items) for ch, items in top_level_streams.items()
    }
    sorted_threads: dict[tuple[str, str], list[SlackMessage]] = {
        key: _sort_stream(items) for key, items in thread_streams.items()
    }

    # Map each message instance (by identity / message_id) to its ordered context stream.
    top_pos_map: dict[tuple[str, str], int] = {}
    for ch, stream in sorted_top_level.items():
        for pos, msg in enumerate(stream):
            top_pos_map[(ch, msg.message_id)] = pos

    thread_pos_map: dict[tuple[str, str, str], int] = {}
    for (ch, tid), stream in sorted_threads.items():
        for pos, msg in enumerate(stream):
            thread_pos_map[(ch, tid, msg.message_id)] = pos

    chunks: list[Chunk] = []
    for anchor in messages:
        ch = _slack_channel_key(anchor)
        ch_threads = referenced_threads_by_ch.get(ch, set())
        eff_tid = anchor.thread_id
        if not eff_tid and (
            (anchor.ts_raw and anchor.ts_raw in ch_threads)
            or anchor.message_id in ch_threads
        ):
            eff_tid = anchor.ts_raw if anchor.ts_raw in ch_threads else anchor.message_id

        # Use thread stream if anchor belongs to a thread with replies (or is a reply),
        # otherwise use the channel's top-level stream.
        thread_stream = sorted_threads.get((ch, eff_tid)) if eff_tid else None
        if thread_stream is not None and (len(thread_stream) > 1 or not anchor.is_thread_root):
            stream = thread_stream
            anchor_pos = thread_pos_map[(ch, eff_tid, anchor.message_id)]
        else:
            stream = sorted_top_level.get(ch, [anchor])
            anchor_pos = top_pos_map.get((ch, anchor.message_id), 0)

        start = max(0, anchor_pos - window)
        end = min(len(stream), anchor_pos + window + 1)
        window_msgs = stream[start:end]

        anchor_line = _format_slack_line(anchor)
        if not anchor_line or not anchor.text.strip():
            continue
        context_lines = [
            _format_slack_line(m)
            for m in window_msgs
            if m.text.strip() and m.message_id != anchor.message_id
        ]

        # Citation metadata strictly references ONLY the anchor message_id.
        anchor_meta: dict[str, Any] = {
            "source_type": "SLACK",
            "source_ref": anchor.message_id,
            "locator": "",
            "message_id": anchor.message_id,
            "anchor_message_id": anchor.message_id,
            "channel_id": anchor.channel_id,
            "channel_name": anchor.channel_name,
            "user_id": anchor.user_id,
            "user_name": anchor.user_name,
            "timestamp": anchor.timestamp,
            "slack_context_window": window,
            "window_message_count": len(window_msgs),
            "context": "\n".join(context_lines),
        }
        if eff_tid:
            anchor_meta["thread_id"] = eff_tid

        chunks.extend(
            _chunk_single_unit(
                text=anchor_line,
                source_type="SLACK",
                source_id=anchor.source_id,
                source_path=anchor.source_path,
                source_ref=anchor.message_id,
                locator="",
                unit_key=f"slack-{anchor.message_id}",
                timestamp=anchor.timestamp,
                base_metadata=anchor_meta,
                settings=cfg,
            )
        )

    return chunks


ParsedItem = PDFPage | DocxSection | TextSection | EmailRecord | SlackMessage


def chunk_items(
    items: Sequence[ParsedItem],
    settings: RetrievalSettings | None = None,
) -> list[Chunk]:
    """Dispatch parsed documents, emails, and Slack messages to their boundary-safe chunkers."""
    cfg = settings or load_retrieval_settings()
    chunks: list[Chunk] = []
    slack_buffer: list[SlackMessage] = []

    def _flush_slack() -> None:
        nonlocal slack_buffer
        if slack_buffer:
            chunks.extend(chunk_slack_messages(slack_buffer, cfg))
            slack_buffer = []

    for item in items:
        if isinstance(item, SlackMessage):
            slack_buffer.append(item)
            continue

        _flush_slack()
        if isinstance(item, PDFPage):
            chunks.extend(chunk_pdf_pages([item], cfg))
        elif isinstance(item, DocxSection):
            chunks.extend(chunk_docx_sections([item], cfg))
        elif isinstance(item, TextSection):
            chunks.extend(chunk_text_sections([item], cfg))
        elif isinstance(item, EmailRecord):
            chunks.extend(chunk_emails([item], cfg))
        else:
            raise ChunkingError(f"Unsupported parsed item type for chunking: {type(item).__name__}")

    _flush_slack()
    return chunks
