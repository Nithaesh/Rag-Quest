"""Unit tests for Developer A ingestion & retrieval modules (Cycles 1-3)."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from collections.abc import Sequence
from pathlib import Path

import docx
import pymupdf
import pytest
from qdrant_client import QdrantClient, models

from core.ingest import (
    ChunkingError,
    DocxSection,
    EmailRecord,
    Embedder,
    EmbeddingError,
    FTSIndexWriter,
    ManifestStore,
    SentenceTransformerEmbedder,
    SlackMessage,
    TextSection,
    UnsupportedFormatError,
    chunk_docx_sections,
    chunk_emails,
    chunk_items,
    chunk_pdf_pages,
    chunk_point_id,
    chunk_slack_messages,
    chunk_text_sections,
    count_tokens,
    l2_normalize_vector,
    normalize_utc_timestamp,
    parse_docx,
    parse_email_attachments,
    parse_emails,
    parse_markdown,
    parse_slack_messages,
    parse_text_file,
    split_text_with_overlap,
)
from core.ingest.config import DEFAULT_CONFIG_PATH, RetrievalSettings, load_retrieval_settings
from core.ingest.detect import detect_sources
from core.ingest.exceptions import (
    DocumentParseError,
    IngestConfigurationError,
    IngestError,
    ManifestError,
    SourceDetectionError,
)
from core.ingest.parse_pdf import parse_pdf, table_to_markdown
from scripts.ingest_all import main as ingest_cli_main
from scripts.ingest_all import run_ingestion


def _write_sample_pdf(
    path: Path,
    pages: list[str],
    *,
    password: str | None = None,
) -> Path:
    """Create a multi-page PDF fixture at path using PyMuPDF."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((50, 72), text)
    if password:
        doc.save(
            path,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw=password,
            user_pw=password,
        )
    else:
        doc.save(path)
    doc.close()
    return path


def _write_pdf_with_table(path: Path) -> Path:
    """Create a single-page PDF fixture containing prose and a vector-drawn table."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 50), "Executive Leadership Roster")

    # Draw a 3x2 table grid with borders so pdfplumber detects cells reliably.
    x0, x1, x2 = 50, 180, 310
    y0, y1, y2, y3 = 80, 110, 140, 170
    for y in (y0, y1, y2, y3):
        page.draw_line((x0, y), (x2, y))
    for x in (x0, x1, x2):
        page.draw_line((x, y0), (x, y3))

    cells = [
        (0, 0, "Name"),
        (0, 1, "Role"),
        (1, 0, "Alice"),
        (1, 1, "CEO"),
        (2, 0, "Bob"),
        (2, 1, "CFO"),
    ]
    xs = [x0 + 8, x1 + 8]
    ys = [y0 + 20, y1 + 20, y2 + 20]
    for row_idx, col_idx, label in cells:
        page.insert_text((xs[col_idx], ys[row_idx]), label)

    doc.save(path)
    doc.close()
    return path


def test_exception_hierarchy() -> None:
    assert issubclass(IngestConfigurationError, IngestError)
    assert issubclass(SourceDetectionError, IngestError)
    assert issubclass(DocumentParseError, IngestError)


def test_load_retrieval_settings_reads_yaml_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "RETRIEVAL_CHUNK_SIZE_TOKENS",
        "RETRIEVAL_CHUNK_OVERLAP_TOKENS",
        "RETRIEVAL_SLACK_CONTEXT_WINDOW",
        "RETRIEVAL_EMBEDDING_MODEL_NAME",
        "RETRIEVAL_EMBEDDING_BATCH_SIZE",
        "RETRIEVAL_QDRANT_PATH",
        "RETRIEVAL_QDRANT_COLLECTION",
        "RETRIEVAL_FTS_SQLITE_PATH",
        "RETRIEVAL_MANIFEST_PATH",
        "RETRIEVAL_DENSE_TOP_K",
        "RETRIEVAL_SPARSE_TOP_K",
        "RETRIEVAL_RRF_K",
        "RETRIEVAL_FINAL_TOP_K",
        "RETRIEVAL_RERANK",
        "RETRIEVAL_RERANKER_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)

    settings = load_retrieval_settings(DEFAULT_CONFIG_PATH, load_env_file=False)

    assert isinstance(settings, RetrievalSettings)
    assert settings.chunk_size_tokens == 500
    assert settings.chunk_overlap_tokens == 80
    assert settings.slack_context_window == 2
    assert settings.embedding_model_name == "BAAI/bge-small-en-v1.5"
    assert settings.embedding_batch_size == 32
    assert settings.qdrant_path == "data/store/qdrant"
    assert settings.qdrant_collection == "chunks"
    assert settings.fts_sqlite_path == "data/store/fts.sqlite"
    assert settings.manifest_path == "data/store/manifest.json"
    assert settings.dense_top_k == 30
    assert settings.sparse_top_k == 30
    assert settings.rrf_k == 60
    assert settings.final_top_k == 8
    assert settings.rerank is False
    assert settings.reranker_model == "BAAI/bge-reranker-base"


def test_retrieval_env_overrides_take_precedence_over_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    yaml_file = tmp_path / "retrieval.yaml"
    yaml_file.write_text(
        "\n".join(
            [
                "chunking:",
                "  chunk_size_tokens: 500",
                "  chunk_overlap_tokens: 80",
                "retrieval:",
                "  final_top_k: 8",
                "  rerank: false",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("RETRIEVAL_CHUNK_SIZE_TOKENS", "300")
    monkeypatch.setenv("RETRIEVAL_FINAL_TOP_K", "12")
    monkeypatch.setenv("RETRIEVAL_RERANK", "true")
    monkeypatch.setenv("RETRIEVAL_QDRANT_PATH", str(tmp_path / "qdrant"))

    settings = load_retrieval_settings(yaml_file, load_env_file=False)

    assert settings.chunk_size_tokens == 300
    assert settings.chunk_overlap_tokens == 80
    assert settings.final_top_k == 12
    assert settings.rerank is True
    assert settings.qdrant_path == str(tmp_path / "qdrant")


def test_invalid_retrieval_config_raises_configuration_error(tmp_path: Path) -> None:
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("chunking: [unclosed", encoding="utf-8")

    with pytest.raises(IngestConfigurationError, match="Invalid YAML"):
        load_retrieval_settings(bad_yaml, load_env_file=False)

    overlap_yaml = tmp_path / "overlap.yaml"
    overlap_yaml.write_text(
        "chunking:\n  chunk_size_tokens: 100\n  chunk_overlap_tokens: 100\n",
        encoding="utf-8",
    )

    with pytest.raises(IngestConfigurationError, match="chunk_overlap_tokens"):
        load_retrieval_settings(overlap_yaml, load_env_file=False)


def test_retrieval_settings_resolve_path(tmp_path: Path) -> None:
    settings = load_retrieval_settings(load_env_file=False)
    rel = settings.resolve_path("data/store/fts.sqlite", base_dir=tmp_path)
    assert rel == (tmp_path / "data/store/fts.sqlite").resolve()

    abs_target = (tmp_path / "custom.sqlite").resolve()
    assert settings.resolve_path(abs_target, base_dir=tmp_path) == abs_target


def test_detect_sources_skips_database_logs_and_hidden_files(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    (raw_dir / "database").mkdir(parents=True)
    (raw_dir / "logs").mkdir(parents=True)
    (raw_dir / "nested" / "logs").mkdir(parents=True)
    (raw_dir / "docs").mkdir(parents=True)
    (raw_dir / "slack").mkdir(parents=True)
    (raw_dir / "emails").mkdir(parents=True)

    # Ignored files and directories
    (raw_dir / ".gitkeep").write_text("", encoding="utf-8")
    (raw_dir / "docs" / "~$temp.docx").write_text("lock", encoding="utf-8")
    (raw_dir / "database" / "records.sqlite").write_bytes(b"sqlite")
    (raw_dir / "logs" / "app.log").write_text("2026-01-01 INFO ok", encoding="utf-8")
    (raw_dir / "nested" / "logs" / "trace.txt").write_text("ignored", encoding="utf-8")
    (raw_dir / "docs" / "diagram.png").write_bytes(b"\x89PNG")

    # Valid ingestible files
    pdf_path = _write_sample_pdf(raw_dir / "docs" / "policy.pdf", ["Policy text"])
    md_path = raw_dir / "docs" / "notes.md"
    md_path.write_text("# Notes\nDetails here.", encoding="utf-8")
    slack_path = raw_dir / "slack" / "general.json"
    slack_path.write_text('[{"message_id": "m1", "text": "hello"}]', encoding="utf-8")
    email_path = raw_dir / "emails" / "thread.txt"
    email_path.write_text("From: a@example.com\nSubject: Hi", encoding="utf-8")

    sources = detect_sources(raw_dir)
    rel_paths = [src.relative_path for src in sources]

    assert rel_paths == [
        "docs/notes.md",
        "docs/policy.pdf",
        "emails/thread.txt",
        "slack/general.json",
    ]
    by_rel = {src.relative_path: src for src in sources}
    assert by_rel["docs/policy.pdf"].file_type == "pdf"
    assert by_rel["docs/notes.md"].file_type == "markdown"
    assert by_rel["emails/thread.txt"].file_type == "email"
    assert by_rel["slack/general.json"].file_type == "slack"

    expected_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    assert by_rel["docs/policy.pdf"].sha256 == expected_sha
    assert by_rel["docs/policy.pdf"].size_bytes == pdf_path.stat().st_size

    # Unknown extension is surfaced only when include_unknown=True
    all_sources = detect_sources(raw_dir, include_unknown=True)
    assert any(src.relative_path == "docs/diagram.png" for src in all_sources)


def test_detect_sources_raises_on_missing_or_file_path(tmp_path: Path) -> None:
    with pytest.raises(SourceDetectionError, match="does not exist"):
        detect_sources(tmp_path / "missing")

    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("hello", encoding="utf-8")
    with pytest.raises(SourceDetectionError, match="not a directory"):
        detect_sources(not_a_dir)


def test_parse_pdf_extracts_page_by_page_with_locators(tmp_path: Path) -> None:
    pdf_path = _write_sample_pdf(
        tmp_path / "briefing.pdf",
        [
            "Page one introduces Project Orion.",
            "Page two covers Q4 budget variance.",
        ],
    )

    pages = parse_pdf(pdf_path, source_id="docs/briefing.pdf")

    assert len(pages) == 2
    assert pages[0].source_id == "docs/briefing.pdf"
    assert pages[0].page_number == 1
    assert pages[0].total_pages == 2
    assert pages[0].locator == "p1"
    assert "Project Orion" in pages[0].text
    assert "budget variance" not in pages[0].text

    assert pages[1].page_number == 2
    assert pages[1].locator == "p2"
    assert "budget variance" in pages[1].text
    assert "Project Orion" not in pages[1].text


def test_parse_pdf_extracts_markdown_tables(tmp_path: Path) -> None:
    pdf_path = _write_pdf_with_table(tmp_path / "roster.pdf")

    pages = parse_pdf(pdf_path)

    assert len(pages) == 1
    page = pages[0]
    assert page.locator == "p1"
    assert "Executive Leadership Roster" in page.raw_text
    assert len(page.tables_markdown) == 1

    table_md = page.tables_markdown[0]
    assert "| Name | Role |" in table_md
    assert "| --- | --- |" in table_md
    assert "| Alice | CEO |" in table_md
    assert "| Bob | CFO |" in table_md
    assert table_md in page.text


def test_parse_pdf_skip_empty_preserves_true_page_locators(tmp_path: Path) -> None:
    pdf_path = _write_sample_pdf(
        tmp_path / "with_blank.pdf",
        ["First page content", "", "Third page content"],
    )

    all_pages = parse_pdf(pdf_path, skip_empty=False)
    assert [p.locator for p in all_pages] == ["p1", "p2", "p3"]
    assert all_pages[1].text == ""

    non_empty_pages = parse_pdf(pdf_path, skip_empty=True)
    assert [p.locator for p in non_empty_pages] == ["p1", "p3"]


def test_table_to_markdown_handles_none_pipes_and_ragged_rows() -> None:
    md = table_to_markdown(
        [
            ["Metric", "Value | Note"],
            ["Revenue", None, "$10M"],
            [None, None, None],
        ]
    )
    assert md == (
        "| Metric | Value \\| Note |  |\n"
        "| --- | --- | --- |\n"
        "| Revenue |  | $10M |"
    )
    assert table_to_markdown([["Only one cell"]]) is None


def test_parse_pdf_error_cases(tmp_path: Path) -> None:
    with pytest.raises(DocumentParseError, match="does not exist"):
        parse_pdf(tmp_path / "nonexistent.pdf")

    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"not a real pdf")
    with pytest.raises(DocumentParseError, match="Failed to parse PDF"):
        parse_pdf(corrupt_pdf)

    locked_pdf = _write_sample_pdf(
        tmp_path / "locked.pdf", ["Secret"], password="top-secret-password"
    )
    with pytest.raises(DocumentParseError, match="password-protected"):
        parse_pdf(locked_pdf)



def _write_sample_docx(path: Path) -> Path:
    """Create a DOCX fixture with nested headings and a multi-row table."""
    doc = docx.Document()
    doc.core_properties.title = "Orion Architecture"
    doc.core_properties.author = "Systems Team"

    doc.add_paragraph("Document preamble before any heading.")
    doc.add_heading("Architecture", level=1)
    doc.add_paragraph("High-level system overview.")
    doc.add_heading("Storage Layer", level=2)
    doc.add_paragraph("Hybrid vector and lexical storage details.")

    table = doc.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "Component"
    table.cell(0, 1).text = "Engine"
    table.cell(1, 0).text = "Dense"
    table.cell(1, 1).text = "Qdrant"
    table.cell(2, 0).text = "Sparse"
    table.cell(2, 1).text = "SQLite FTS5"

    doc.add_heading("Operations", level=1)
    doc.add_paragraph("Nightly index verification steps.")

    doc.save(path)
    return path


def test_parse_docx_tracks_heading_hierarchy_and_markdown_tables(tmp_path: Path) -> None:
    docx_path = _write_sample_docx(tmp_path / "architecture.docx")

    sections = parse_docx(docx_path, source_id="docs/architecture.docx")

    assert len(sections) == 4
    assert all(isinstance(sec, DocxSection) for sec in sections)

    assert sections[0].locator == "s1"
    assert sections[0].heading_path == []
    assert "Document preamble" in sections[0].text

    assert sections[1].heading == "Architecture"
    assert sections[1].heading_level == 1
    assert sections[1].heading_path == ["Architecture"]
    assert sections[1].locator == "Architecture"
    assert "High-level system overview." in sections[1].text

    assert sections[2].heading == "Storage Layer"
    assert sections[2].heading_level == 2
    assert sections[2].heading_path == ["Architecture", "Storage Layer"]
    assert sections[2].locator == "Architecture > Storage Layer"
    assert len(sections[2].tables_markdown) == 1
    table_md = sections[2].tables_markdown[0]
    assert "| Component | Engine |" in table_md
    assert "| --- | --- |" in table_md
    assert "| Dense | Qdrant |" in table_md
    assert "| Sparse | SQLite FTS5 |" in table_md
    assert table_md in sections[2].text
    assert sections[2].metadata["title"] == "Orion Architecture"

    assert sections[3].heading == "Operations"
    assert sections[3].heading_path == ["Operations"]
    assert sections[3].locator == "Operations"


def test_parse_docx_error_cases(tmp_path: Path) -> None:
    with pytest.raises(DocumentParseError, match="does not exist"):
        parse_docx(tmp_path / "missing.docx")

    corrupt = tmp_path / "corrupt.docx"
    corrupt.write_bytes(b"not a valid zip docx")
    with pytest.raises(DocumentParseError, match="Failed to parse DOCX"):
        parse_docx(corrupt)


def test_parse_markdown_splits_by_heading_and_ignores_code_fences(tmp_path: Path) -> None:
    md_path = tmp_path / "runbook.md"
    md_path.write_text(
        "\n".join(
            [
                "Introductory note before headings.",
                "",
                "# Deployment",
                "Deploy via container registry.",
                "",
                "```bash",
                "# This comment inside a fence is NOT a heading",
                "echo ok",
                "```",
                "",
                "## Rollback",
                "Revert to previous digest.",
            ]
        ),
        encoding="utf-8",
    )

    sections = parse_markdown(md_path, source_id="docs/runbook.md")

    assert len(sections) == 3
    assert all(isinstance(sec, TextSection) for sec in sections)
    assert sections[0].locator == "s1"
    assert "Introductory note" in sections[0].text

    assert sections[1].locator == "Deployment"
    assert "# This comment inside a fence is NOT a heading" in sections[1].text
    assert "Revert to previous digest" not in sections[1].text

    assert sections[2].locator == "Rollback"
    assert sections[2].heading_path == ["Deployment", "Rollback"]
    assert "Revert to previous digest." in sections[2].text


def test_parse_text_file_produces_clean_sections(tmp_path: Path) -> None:
    txt_path = tmp_path / "notes.txt"
    txt_path.write_text(
        "\n".join(
            [
                "Overview",
                "========",
                "First section details.",
                "",
                "Action Items",
                "------------",
                "Follow up with finance.",
                "",
                "---",
                "",
                "Appendix paragraph without heading.",
            ]
        ),
        encoding="utf-8",
    )

    sections = parse_text_file(txt_path, source_id="docs/notes.txt")

    assert len(sections) == 3
    assert sections[0].locator == "Overview"
    assert "First section details." in sections[0].text
    assert sections[1].locator == "Action Items"
    assert "Follow up with finance." in sections[1].text
    assert sections[2].locator == "s3"
    assert "Appendix paragraph" in sections[2].text


def test_normalize_utc_timestamp_handles_varied_formats() -> None:
    assert normalize_utc_timestamp("2026-03-15T19:30:00+05:30") == "2026-03-15T14:00:00Z"
    assert normalize_utc_timestamp("2026-03-15T14:00:00Z") == "2026-03-15T14:00:00Z"
    assert normalize_utc_timestamp("Sun, 15 Mar 2026 10:00:00 -0400") == "2026-03-15T14:00:00Z"
    assert normalize_utc_timestamp("1773583200") == "2026-03-15T14:00:00Z"

    with pytest.raises(DocumentParseError):
        normalize_utc_timestamp("not-a-timestamp")
    with pytest.raises(DocumentParseError):
        normalize_utc_timestamp(None)


def test_parse_emails_handles_key_variations_and_utc_timestamps(tmp_path: Path) -> None:
    emails_path = tmp_path / "emails.json"
    payload = {
        "emails": [
            {
                "id": "email-001",
                "from": {"name": "Alice", "email": "alice@example.com"},
                "to": ["bob@example.com", "carol@example.com"],
                "sent_at": "2026-04-01T15:00:00+02:00",
                "subject": "Q1 Closeout",
                "text": "Please review attached Q1 summary.",
                "attachments": [
                    {"filename": "q1_summary.pdf", "path": "attachments/q1_summary.pdf"}
                ],
            },
            {
                "email_id": "email-002",
                "sender": "bob@example.com",
                "recipients": "alice@example.com",
                "date": "Wed, 01 Apr 2026 14:30:00 -0400",
                "subject": "Re: Q1 Closeout",
                "body": "Looks good from finance.",
            },
        ]
    }
    emails_path.write_text(json.dumps(payload), encoding="utf-8")

    records = parse_emails(emails_path, source_id="emails/emails.json")

    assert len(records) == 2
    assert all(isinstance(rec, EmailRecord) for rec in records)

    e1, e2 = records
    assert e1.source_type == "EMAIL"
    assert e1.source_ref == "email-001"
    assert e1.locator == ""
    assert e1.sender == "Alice <alice@example.com>"
    assert e1.recipients == ["bob@example.com", "carol@example.com"]
    assert e1.timestamp == "2026-04-01T13:00:00Z"
    assert e1.attachments == ["attachments/q1_summary.pdf"]
    assert "Subject: Q1 Closeout" in e1.text
    assert "Please review attached Q1 summary." in e1.text

    assert e2.source_type == "EMAIL"
    assert e2.source_ref == "email-002"
    assert e2.locator == ""
    assert e2.recipients == ["alice@example.com"]
    assert e2.timestamp == "2026-04-01T18:30:00Z"


def test_parse_email_attachments_routes_parsers_with_parent_email_id(tmp_path: Path) -> None:
    emails_dir = tmp_path / "emails"
    att_dir = emails_dir / "attachments"
    att_dir.mkdir(parents=True)

    _write_sample_pdf(att_dir / "q1_report.pdf", ["PDF attachment page 1"])
    _write_sample_docx(att_dir / "spec.docx")
    (att_dir / "notes.md").write_text("# Attachment Notes\nVerified.", encoding="utf-8")
    (att_dir / "readme.txt").write_text("Plain attachment content.", encoding="utf-8")
    (att_dir / "raw.bin").write_bytes(b"\x00\x01\x02")

    emails_path = emails_dir / "emails.json"
    emails_path.write_text(
        json.dumps(
            [
                {
                    "email_id": "em-attach-1",
                    "sender": "lead@example.com",
                    "recipients": ["team@example.com"],
                    "timestamp": "2026-04-02T09:00:00Z",
                    "subject": "Docs Pack",
                    "body": "See attached files.",
                    "attachments": [
                        "q1_report.pdf",
                        "attachments/spec.docx",
                        "notes.md",
                        "readme.txt",
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )

    emails = parse_emails(emails_path, source_id="emails/emails.json")
    parsed_attachments = parse_email_attachments(
        emails, emails_path=emails_path, raw_root=tmp_path
    )

    assert len(parsed_attachments) > 0
    for unit in parsed_attachments:
        assert unit.metadata["parent_email_id"] == "em-attach-1"
        assert unit.metadata["email_id"] == "em-attach-1"
        assert unit.metadata["is_email_attachment"] is True
        assert unit.metadata["email_subject"] == "Docs Pack"

    assert any("PDF attachment page 1" in u.text for u in parsed_attachments)
    assert any(
        isinstance(u, DocxSection) and "| Dense | Qdrant |" in u.text
        for u in parsed_attachments
    )
    assert any(
        isinstance(u, TextSection) and u.locator == "Attachment Notes"
        for u in parsed_attachments
    )

    # Unsupported attachment format raises UnsupportedFormatError unless ignored
    bad_email = emails[0].model_copy(update={"attachments": ["raw.bin"]})
    with pytest.raises(UnsupportedFormatError):
        parse_email_attachments([bad_email], emails_path=emails_path)
    assert (
        parse_email_attachments([bad_email], emails_path=emails_path, ignore_unsupported=True)
        == []
    )


def test_parse_slack_messages_with_channels_users_and_thread_ordering(tmp_path: Path) -> None:
    slack_dir = tmp_path / "slack"
    slack_dir.mkdir(parents=True)

    (slack_dir / "channels.json").write_text(
        json.dumps([{"id": "C01", "name": "incidents"}, {"id": "C02", "name": "general"}]),
        encoding="utf-8",
    )
    (slack_dir / "users.json").write_text(
        json.dumps(
            [
                {"id": "U01", "real_name": "Alice Chen"},
                {"id": "U02", "profile": {"display_name": "Bob Diaz"}},
            ]
        ),
        encoding="utf-8",
    )

    # Deliberately supply messages out of chronological/thread order
    messages_path = slack_dir / "messages.json"
    messages_path.write_text(
        json.dumps(
            [
                {
                    "message_id": "m-reply-2",
                    "channel": "C01",
                    "user": "U02",
                    "ts": "1773583220",
                    "thread_ts": "1773583200",
                    "text": "Ack <@U01>, restarting worker.",
                },
                {
                    "message_id": "m-general-1",
                    "channel": "C02",
                    "user": "U01",
                    "timestamp": "2026-03-15T14:00:05Z",
                    "text": "Lunch is here.",
                },
                {
                    "message_id": "m-main-after",
                    "channel": "C01",
                    "user": "U01",
                    "ts": "1773583210",
                    "text": "Unrelated status ping.",
                },
                {
                    "message_id": "m-root",
                    "channel": "C01",
                    "user": "U01",
                    "ts": "1773583200",
                    "text": "Queue latency spiked.",
                },
            ]
        ),
        encoding="utf-8",
    )

    messages = parse_slack_messages(messages_path, source_id="slack/messages.json")

    assert len(messages) == 4
    assert all(isinstance(m, SlackMessage) for m in messages)
    assert all(m.source_type == "SLACK" for m in messages)
    assert all(m.locator == "" for m in messages)
    assert [m.source_ref for m in messages] == [m.message_id for m in messages]

    # C01 thread root -> thread reply -> unthreaded C01 -> C02
    assert [m.message_id for m in messages] == [
        "m-root",
        "m-reply-2",
        "m-main-after",
        "m-general-1",
    ]
    assert messages[0].channel_name == "incidents"
    assert messages[0].user_name == "Alice Chen"
    assert messages[0].timestamp == "2026-03-15T14:00:00Z"
    assert messages[1].user_name == "Bob Diaz"
    assert "@Alice Chen" in messages[1].text


def test_chunk_overlap_and_strict_no_cross_page_or_heading_boundaries(tmp_path: Path) -> None:
    settings = RetrievalSettings(chunk_size_tokens=500, chunk_overlap_tokens=80)

    # Single page with 620 distinct word tokens -> must split into 2 chunks with ~80-token overlap
    page1_lines = [
        " ".join(f"alpha{i}" for i in range(start, min(start + 12, 620)))
        for start in range(0, 620, 12)
    ]
    page2_words = [f"beta{i}" for i in range(20)]
    pdf_path = _write_sample_pdf(
        tmp_path / "multi.pdf",
        ["\n".join(page1_lines), " ".join(page2_words)],
    )
    pages = parse_pdf(pdf_path, source_id="docs/multi.pdf")
    pdf_chunks = chunk_pdf_pages(pages, settings)

    p1_chunks = [c for c in pdf_chunks if c.locator == "p1"]
    p2_chunks = [c for c in pdf_chunks if c.locator == "p2"]
    assert len(p1_chunks) == 2
    assert len(p2_chunks) == 1
    assert p1_chunks[0].token_count <= 500
    assert p1_chunks[1].token_count <= 500

    # Verify overlap words exist between p1 chunk 0 and p1 chunk 1
    c0_tokens = p1_chunks[0].text.split()
    c1_tokens = p1_chunks[1].text.split()
    overlap = [tok for tok in c0_tokens[-80:] if tok in c1_tokens[:80]]
    assert len(overlap) == 80

    # Strict no-cross-page invariant
    assert all("beta0" not in c.text for c in p1_chunks)
    assert all("alpha" not in c.text for c in p2_chunks)

    # Strict no-cross-heading invariant for DOCX and Markdown
    md_path = tmp_path / "sections.md"
    md_path.write_text("# SecA\nAlphaOnly\n\n# SecB\nBetaOnly\n", encoding="utf-8")
    md_chunks = chunk_text_sections(parse_markdown(md_path), settings)
    assert len(md_chunks) == 2
    assert md_chunks[0].locator == "SecA"
    assert "BetaOnly" not in md_chunks[0].text
    assert md_chunks[1].locator == "SecB"
    assert "AlphaOnly" not in md_chunks[1].text

    docx_chunks = chunk_docx_sections(parse_docx(_write_sample_docx(tmp_path / "d.docx")), settings)
    arch_chunks = [c for c in docx_chunks if c.locator == "Architecture"]
    ops_chunks = [c for c in docx_chunks if c.locator == "Operations"]
    assert arch_chunks and ops_chunks
    assert all("Nightly index verification" not in c.text for c in arch_chunks)
    assert all("High-level system overview" not in c.text for c in ops_chunks)


def test_chunk_emails_never_merges_across_email_ids(tmp_path: Path) -> None:
    settings = RetrievalSettings(chunk_size_tokens=500, chunk_overlap_tokens=80)
    emails_path = tmp_path / "emails.json"
    emails_path.write_text(
        json.dumps(
            [
                {
                    "email_id": "em-1",
                    "sender": "a@co.com",
                    "recipients": ["b@co.com"],
                    "timestamp": "2026-04-01T10:00:00Z",
                    "subject": "First",
                    "body": " ".join(f"em1tok{i}" for i in range(560)),
                },
                {
                    "email_id": "em-2",
                    "sender": "b@co.com",
                    "recipients": ["a@co.com"],
                    "timestamp": "2026-04-01T11:00:00Z",
                    "subject": "Second",
                    "body": "Short second email unique marker em2only.",
                },
            ]
        ),
        encoding="utf-8",
    )

    chunks = chunk_emails(parse_emails(emails_path), settings)
    em1_chunks = [c for c in chunks if c.source_ref == "em-1"]
    em2_chunks = [c for c in chunks if c.source_ref == "em-2"]

    assert len(em1_chunks) == 2
    assert len(em2_chunks) == 1
    assert all(c.source_type == "EMAIL" and c.locator == "" for c in chunks)
    assert all("em2only" not in c.text for c in em1_chunks)
    assert all("em1tok" not in c.text for c in em2_chunks)


def test_chunk_slack_uses_context_window_and_cites_only_anchor_id(tmp_path: Path) -> None:
    settings = RetrievalSettings(
        chunk_size_tokens=500,
        chunk_overlap_tokens=80,
        slack_context_window=2,
    )
    slack_path = tmp_path / "messages.json"
    slack_path.write_text(
        json.dumps(
            [
                {
                    "message_id": f"c1-m{i}",
                    "channel": "eng",
                    "user": f"u{i}",
                    "ts": f"177358320{i}",
                    "text": f"Eng message {i}",
                }
                for i in range(6)
            ]
            + [
                {
                    "message_id": "c1-thread-root",
                    "channel": "eng",
                    "user": "u1",
                    "ts": "1773583300",
                    "text": "Thread root topic",
                },
                {
                    "message_id": "c1-thread-r1",
                    "channel": "eng",
                    "user": "u2",
                    "ts": "1773583310",
                    "thread_ts": "1773583300",
                    "text": "Thread reply one",
                },
                {
                    "message_id": "c2-other",
                    "channel": "random",
                    "user": "u9",
                    "ts": "1773583203",
                    "text": "Random channel secret",
                },
            ]
        ),
        encoding="utf-8",
    )

    chunks = chunk_slack_messages(parse_slack_messages(slack_path), settings)
    by_anchor = {c.source_ref: c for c in chunks}

    # Anchor c1-m3 must include +-2 in #eng top-level (m1, m2, m3, m4, m5), not m0 or #random
    c3 = by_anchor["c1-m3"]
    assert c3.source_type == "SLACK"
    assert c3.source_ref == "c1-m3"
    assert c3.locator == ""
    assert c3.metadata["anchor_message_id"] == "c1-m3"
    assert c3.metadata["message_id"] == "c1-m3"
    assert "c1-m2" not in json.dumps(c3.metadata)
    assert "c1-m4" not in json.dumps(c3.metadata)
    assert "Eng message 3" in c3.text
    assert "Eng message 1" not in c3.text
    assert "Eng message 1" in c3.metadata["context"]
    assert "Eng message 5" in c3.metadata["context"]
    assert "Eng message 0" not in c3.metadata["context"]
    assert "Random channel secret" not in c3.metadata["context"]
    assert "Thread reply one" not in c3.metadata["context"]

    # Thread reply stays scoped to its thread (root + reply), not #random or unrelated channel msgs
    tr1 = by_anchor["c1-thread-r1"]
    assert tr1.source_ref == "c1-thread-r1"
    assert "Thread reply one" in tr1.text
    assert "Thread root topic" not in tr1.text
    assert "Thread root topic" in tr1.metadata["context"]
    assert "Eng message 5" not in tr1.metadata["context"]

    # #random message stays isolated
    rand = by_anchor["c2-other"]
    assert "Eng message" not in rand.text


def test_chunk_items_propagates_attachment_parent_metadata_and_validates_bounds(
    tmp_path: Path,
) -> None:
    emails_dir = tmp_path / "emails"
    att_dir = emails_dir / "attachments"
    att_dir.mkdir(parents=True)
    _write_sample_pdf(att_dir / "brief.pdf", ["Attachment briefing line."])

    emails_path = emails_dir / "emails.json"
    emails_path.write_text(
        json.dumps(
            [
                {
                    "email_id": "em-parent-99",
                    "sender": "exec@co.com",
                    "recipients": ["ops@co.com"],
                    "timestamp": "2026-04-03T12:00:00Z",
                    "subject": "Briefing",
                    "body": "Attached is the briefing.",
                    "attachments": ["brief.pdf"],
                }
            ]
        ),
        encoding="utf-8",
    )

    emails = parse_emails(emails_path, source_id="emails/emails.json")
    attachments = parse_email_attachments(emails, emails_path=emails_path, raw_root=tmp_path)
    chunks = chunk_items([*emails, *attachments], RetrievalSettings())

    att_chunks = [c for c in chunks if c.source_type == "PDF"]
    assert len(att_chunks) == 1
    assert att_chunks[0].metadata["parent_email_id"] == "em-parent-99"
    assert att_chunks[0].locator == "p1"
    assert count_tokens(att_chunks[0].text) > 0

    with pytest.raises(ChunkingError):
        split_text_with_overlap("hello world", chunk_size_tokens=0, chunk_overlap_tokens=0)


class _FakeDeterministicEmbedder:
    """Fast deterministic L2-normalized embedder for offline Cycle 3 tests."""

    def __init__(self, dim: int = 16) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def _encode_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for idx, token in enumerate(text.lower().split()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:2], "big") % self.dim
            sign = 1.0 if digest[2] % 2 == 0 else -1.0
            vec[bucket] += sign * (1.0 + (idx % 3) * 0.1)
        if not any(vec):
            vec[0] = 1.0
        return l2_normalize_vector(vec)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        batch = list(texts)
        self.calls.append(batch)
        return [self._encode_one(text) for text in batch]

    def embed_query(self, text: str) -> list[float]:
        return self._encode_one(text)


def test_sentence_transformer_embedder_lazy_loading_batching_and_errors() -> None:
    load_count = 0
    encode_batches: list[list[str]] = []

    class _MockModel:
        def encode(
            self,
            texts: Sequence[str],
            *,
            batch_size: int = 32,
            normalize_embeddings: bool = False,
            convert_to_numpy: bool = True,
            show_progress_bar: bool = False,
        ) -> list[list[float]]:
            assert batch_size == 2
            assert normalize_embeddings is True
            assert convert_to_numpy is True
            assert show_progress_bar is False
            batch = list(texts)
            encode_batches.append(batch)
            return [[3.0, 4.0] for _ in batch]

    def _loader(model_name: str) -> _MockModel:
        nonlocal load_count
        assert model_name == "BAAI/bge-small-en-v1.5"
        load_count += 1
        return _MockModel()

    embedder = SentenceTransformerEmbedder(
        model_name="BAAI/bge-small-en-v1.5",
        batch_size=2,
        model_loader=_loader,
    )
    assert isinstance(embedder, Embedder)
    assert not embedder.is_loaded
    assert load_count == 0
    assert embedder.embed_texts([]) == []
    assert not embedder.is_loaded

    vectors = embedder.embed_texts(["a", "b", "c", "d", "e"])
    assert embedder.is_loaded
    assert load_count == 1
    assert [len(b) for b in encode_batches] == [2, 2, 1]
    assert len(vectors) == 5
    for vec in vectors:
        assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-6)
        assert math.isclose(vec[0], 0.6, rel_tol=1e-6)
        assert math.isclose(vec[1], 0.8, rel_tol=1e-6)

    q_vec = embedder.embed_query("search query")
    assert load_count == 1
    assert math.isclose(sum(v * v for v in q_vec), 1.0, rel_tol=1e-6)

    # Load failure chains into EmbeddingError
    failing_loader_embedder = SentenceTransformerEmbedder(
        model_name="broken/model",
        batch_size=4,
        model_loader=lambda _: (_ for _ in ()).throw(RuntimeError("weights missing")),
    )
    with pytest.raises(EmbeddingError, match="Failed to load embedding model") as load_exc:
        failing_loader_embedder.embed_texts(["hello"])
    assert isinstance(load_exc.value, IngestError)
    assert isinstance(load_exc.value.__cause__, RuntimeError)

    # Encode failure chains into EmbeddingError
    class _BrokenEncodeModel:
        def encode(self, texts: Sequence[str], **kwargs: object) -> list[list[float]]:
            raise ValueError("device oom")

    failing_encode_embedder = SentenceTransformerEmbedder(
        model_name="broken/encode",
        batch_size=2,
        model_loader=lambda _: _BrokenEncodeModel(),
    )
    with pytest.raises(EmbeddingError, match="Failed to encode batch") as enc_exc:
        failing_encode_embedder.embed_query("boom")
    assert isinstance(enc_exc.value.__cause__, ValueError)


def test_manifest_store_atomic_updates_change_detection_and_catalog(tmp_path: Path) -> None:
    manifest_path = tmp_path / "store" / "manifest.json"
    store = ManifestStore(manifest_path)

    assert store.list_entries() == []
    assert store.has_changed("docs/a.pdf", "hash1") is True

    entry = store.record_update(
        relative_path="docs/a.pdf",
        sha256="hash1",
        source_kind="pdf",
        chunk_count=4,
        size_bytes=512,
    )
    assert entry.ingested_at.endswith("Z")
    assert manifest_path.exists()
    assert not list(manifest_path.parent.glob("*.tmp"))

    assert store.has_changed("docs/a.pdf", "hash1") is False
    assert store.has_changed("docs/a.pdf", "hash2") is True

    store.record_update(
        relative_path="slack/messages.json",
        sha256="hash-slack",
        source_kind="slack",
        chunk_count=3,
        size_bytes=256,
    )

    reloaded = ManifestStore(manifest_path)
    all_entries = reloaded.list_entries()
    assert [item.relative_path for item in all_entries] == [
        "docs/a.pdf",
        "slack/messages.json",
    ]
    assert [item.relative_path for item in reloaded.list_entries(source_kind="pdf")] == [
        "docs/a.pdf"
    ]

    corrupt_path = tmp_path / "corrupt_manifest.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ManifestError, match="Invalid JSON"):
        ManifestStore(corrupt_path)


def _create_full_raw_corpus(raw_dir: Path) -> dict[str, Path]:
    """Build temp PDF, DOCX, MD, TXT, emails.json, and Slack messages.json fixtures."""
    docs_dir = raw_dir / "docs"
    emails_dir = raw_dir / "emails"
    slack_dir = raw_dir / "slack"
    docs_dir.mkdir(parents=True)
    emails_dir.mkdir(parents=True)
    slack_dir.mkdir(parents=True)

    pdf_path = _write_sample_pdf(
        docs_dir / "quarterly.pdf",
        ["UniquePdfToken Orion revenue rose 18 percent in Q1."],
    )
    docx_path = _write_sample_docx(docs_dir / "architecture.docx")

    md_path = docs_dir / "runbook.md"
    md_path.write_text(
        "# Failover Procedure\nUniqueMdToken Execute database failover checklist.\n",
        encoding="utf-8",
    )

    txt_path = docs_dir / "notes.txt"
    txt_path.write_text(
        "Incident Notes\n==============\nUniqueTxtAlpha Initial cache warm-up note.\n",
        encoding="utf-8",
    )

    emails_path = emails_dir / "emails.json"
    emails_path.write_text(
        json.dumps(
            [
                {
                    "email_id": "em-101",
                    "sender": "alice@example.com",
                    "recipients": ["bob@example.com"],
                    "timestamp": "2026-04-10T09:30:00Z",
                    "subject": "Vendor Audit",
                    "body": "UniqueEmailToken Please verify vendor invoice #4421.",
                }
            ]
        ),
        encoding="utf-8",
    )

    (slack_dir / "channels.json").write_text(
        json.dumps([{"id": "C10", "name": "ops"}]),
        encoding="utf-8",
    )
    (slack_dir / "users.json").write_text(
        json.dumps([{"id": "U10", "real_name": "Carol Lee"}]),
        encoding="utf-8",
    )
    slack_path = slack_dir / "messages.json"
    slack_path.write_text(
        json.dumps(
            [
                {
                    "message_id": "slk-1",
                    "channel": "C10",
                    "user": "U10",
                    "ts": "1775813400",
                    "text": "UniqueSlackToken Deployed patch v2.4 to prod.",
                }
            ]
        ),
        encoding="utf-8",
    )

    return {
        "pdf": pdf_path,
        "docx": docx_path,
        "md": md_path,
        "txt": txt_path,
        "email": emails_path,
        "slack": slack_path,
    }


def _write_temp_retrieval_yaml(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "retrieval.yaml"
    store_dir = tmp_path / "store"
    cfg_path.write_text(
        "\n".join(
            [
                f'raw_data_dir: "{(tmp_path / "raw").as_posix()}"',
                "embeddings:",
                '  model_name: "BAAI/bge-small-en-v1.5"',
                "  batch_size: 4",
                "storage:",
                f'  qdrant_path: "{(store_dir / "qdrant").as_posix()}"',
                '  qdrant_collection: "chunks"',
                f'  fts_sqlite_path: "{(store_dir / "fts.sqlite").as_posix()}"',
                f'  manifest_path: "{(store_dir / "manifest.json").as_posix()}"',
            ]
        ),
        encoding="utf-8",
    )
    return cfg_path


def test_full_ingest_qdrant_fts5_and_incremental_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw_dir = tmp_path / "raw"
    files = _create_full_raw_corpus(raw_dir)
    cfg_path = _write_temp_retrieval_yaml(tmp_path)
    settings = load_retrieval_settings(cfg_path, load_env_file=False)
    fake_embedder = _FakeDeterministicEmbedder(dim=16)

    # 1. Full initial ingest across PDF, DOCX, MD, TXT, emails.json, Slack messages.json
    summary1 = run_ingestion(
        raw_dir=raw_dir,
        config_path=cfg_path,
        settings=settings,
        embedder=fake_embedder,
    )
    assert summary1.failed_files == 0
    assert summary1.indexed_files == 6
    assert summary1.skipped_unchanged == 0
    assert summary1.skipped_other == 2  # channels.json & users.json
    assert summary1.total_chunks_indexed >= 8
    assert len(fake_embedder.calls) > 0

    # Verify Qdrant payloads exclude raw text and use deterministic UUID5 point IDs + Cosine
    qdrant_dir = settings.resolve_path(settings.qdrant_path)
    fts_path = settings.resolve_path(settings.fts_sqlite_path)
    manifest_path = settings.resolve_path(settings.manifest_path)

    client = QdrantClient(path=str(qdrant_dir))
    try:
        info = client.get_collection(settings.qdrant_collection)
        assert info.config.params.vectors.distance == models.Distance.COSINE
        assert info.config.params.vectors.size == 16

        points, _ = client.scroll(
            collection_name=settings.qdrant_collection,
            limit=100,
            with_payload=True,
            with_vectors=False,
        )
    finally:
        client.close()

    assert len(points) == summary1.total_chunks_indexed
    seen_types: set[str] = set()
    chunk_ids_from_qdrant: list[str] = []

    with FTSIndexWriter(fts_path) as fts:
        assert fts.count() == len(points)
        for point in points:
            payload = point.payload or {}
            chunk_id = payload["chunk_id"]
            chunk_ids_from_qdrant.append(chunk_id)
            assert str(point.id) == chunk_point_id(chunk_id)
            assert uuid.UUID(str(point.id)).version == 5
            assert "text" not in payload
            assert "raw_text" not in payload
            assert "body" not in payload
            assert "source_type" in payload
            assert "source_id" in payload
            assert "source_ref" in payload
            assert "locator" in payload
            seen_types.add(str(payload["source_type"]))

            record = fts.get_chunk(chunk_id)
            assert record is not None
            assert record.text.strip() != ""
            assert record.text not in json.dumps(payload)
            assert record.source_type == payload["source_type"]
            assert record.source_ref == payload["source_ref"]
            assert record.locator == payload["locator"]
            assert record.metadata["source_id"] == payload["source_id"]

        batch_records = fts.get_chunks_by_ids(chunk_ids_from_qdrant)
        assert len(batch_records) == len(points)

    assert seen_types == {"PDF", "DOCX", "MARKDOWN", "TEXT", "EMAIL", "SLACK"}

    # Verify FTS5 schema & MATCH query behavior
    conn = sqlite3.connect(str(fts_path))
    try:
        schema_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'chunks_fts'"
        ).fetchone()
        assert schema_row is not None
        assert "chunk_id UNINDEXED" in schema_row[0]

        match_rows = conn.execute(
            "SELECT chunk_id, source_type, source_ref, locator, timestamp, metadata "
            "FROM chunks_fts WHERE chunks_fts MATCH ?",
            ("UniqueEmailToken",),
        ).fetchall()
        assert len(match_rows) == 1
        assert match_rows[0][1] == "EMAIL"
        assert match_rows[0][2] == "em-101"
        assert json.loads(match_rows[0][5])["sender"] == "alice@example.com"
    finally:
        conn.close()

    # 2. Second run with unchanged files must skip all 6 sources without calling embedder
    fake_embedder.calls.clear()
    summary2 = run_ingestion(
        raw_dir=raw_dir,
        config_path=cfg_path,
        settings=settings,
        embedder=fake_embedder,
    )
    assert summary2.indexed_files == 0
    assert summary2.skipped_unchanged == 6
    assert summary2.failed_files == 0
    assert fake_embedder.calls == []

    # 3. Modify one file -> stale chunks deleted and updated chunks indexed cleanly
    files["txt"].write_text(
        "Updated Notes\n=============\nUniqueTxtBeta Replaced previous note content.\n",
        encoding="utf-8",
    )
    fake_embedder.calls.clear()
    summary3 = run_ingestion(
        raw_dir=raw_dir,
        config_path=cfg_path,
        settings=settings,
        embedder=fake_embedder,
    )
    assert summary3.indexed_files == 1
    assert summary3.skipped_unchanged == 5
    assert summary3.failed_files == 0
    assert len(fake_embedder.calls) == 1

    conn = sqlite3.connect(str(fts_path))
    try:
        old_hits = conn.execute(
            "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?",
            ("UniqueTxtAlpha",),
        ).fetchall()
        new_hits = conn.execute(
            "SELECT chunk_id, locator FROM chunks_fts WHERE chunks_fts MATCH ?",
            ("UniqueTxtBeta",),
        ).fetchall()
        assert old_hits == []
        assert len(new_hits) == 1
        assert new_hits[0][1] == "Updated Notes"
    finally:
        conn.close()

    manifest_entries = ManifestStore(manifest_path).list_entries()
    assert len(manifest_entries) == 6
    notes_entry = ManifestStore(manifest_path).get("docs/notes.txt")
    assert notes_entry is not None
    assert notes_entry.sha256 == hashlib.sha256(files["txt"].read_bytes()).hexdigest()

    # 4. CLI entrypoint with --force re-indexes all 6 sources idempotently
    monkeypatch.setattr(
        "scripts.ingest_all.SentenceTransformerEmbedder",
        lambda settings=None: _FakeDeterministicEmbedder(dim=16),
    )
    exit_code = ingest_cli_main(
        ["--raw-dir", str(raw_dir), "--config", str(cfg_path), "--force"]
    )
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "RagQuest Ingestion Summary" in captured
    assert "Indexed=6" in captured
    assert "docs/notes.txt" in captured

    with FTSIndexWriter(fts_path) as fts_after:
        assert fts_after.count() == len(points)


# ---------------------------------------------------------------------------
# Cycle 4: Hybrid Retrieval, Reranking, Query Transform & Contract Tool Tests
# ---------------------------------------------------------------------------


def _build_cycle4_indexed_corpus(
    tmp_path: Path,
) -> tuple[RetrievalSettings, _FakeDeterministicEmbedder]:
    """Index a mixed DOC + EMAIL + SLACK corpus with timestamps and doc metadata."""
    from core.ingest import Chunk, HybridIndexer

    store_dir = tmp_path / "store_c4"
    qdrant_dir = store_dir / "qdrant"
    fts_path = store_dir / "fts.sqlite"
    manifest_path = store_dir / "manifest.json"

    settings = RetrievalSettings(
        raw_data_dir=str(tmp_path / "raw"),
        qdrant_path=str(qdrant_dir),
        qdrant_collection="chunks",
        fts_sqlite_path=str(fts_path),
        manifest_path=str(manifest_path),
        dense_top_k=10,
        sparse_top_k=10,
        rrf_k=60,
        final_top_k=8,
        rerank=False,
    )
    embedder = _FakeDeterministicEmbedder(dim=16)

    chunks = [
        Chunk(
            chunk_id="chunk-doc-pdf-1",
            source_type="PDF",
            source_id="docs/policy.pdf",
            source_path=tmp_path / "raw" / "docs" / "policy.pdf",
            source_ref="docs/policy.pdf",
            locator="p3",
            chunk_index=0,
            text="EMP-001 authorized Q1 budget variance override under policy v2.",
            token_count=10,
            timestamp="2026-04-02T10:00:00Z",
            metadata={"doc_type": "policy", "version": "2", "entities": ["EMP-001"]},
        ),
        Chunk(
            chunk_id="chunk-doc-md-1",
            source_type="MARKDOWN",
            source_id="docs/runbook.md",
            source_path=tmp_path / "raw" / "docs" / "runbook.md",
            source_ref="docs/runbook.md",
            locator="Escalation",
            chunk_index=0,
            text="Legacy escalation runbook archived before April freeze.",
            token_count=7,
            timestamp="2026-03-10T08:00:00Z",
            metadata={"doc_type": "runbook", "version": "1"},
        ),
        Chunk(
            chunk_id="chunk-doc-txt-1",
            source_type="TEXT",
            source_id="docs/memo.txt",
            source_path=tmp_path / "raw" / "docs" / "memo.txt",
            source_ref="docs/memo.txt",
            locator="",
            chunk_index=0,
            text="General office memo regarding quarterly planning.",
            token_count=6,
            timestamp="2026-04-15T12:00:00Z",
            metadata={"doc_type": "memo", "version": "1"},
        ),
        Chunk(
            chunk_id="chunk-email-1",
            source_type="EMAIL",
            source_id="emails/emails.json",
            source_path=tmp_path / "raw" / "emails" / "emails.json",
            source_ref="EM-0001",
            locator="",
            chunk_index=0,
            text="Subject: Override Approval. EMP-001 approved vendor invoice #4421.",
            token_count=9,
            timestamp="2026-04-03T15:30:00Z",
            metadata={"sender": "alice@example.com", "entities": ["EMP-001"]},
        ),
        Chunk(
            chunk_id="chunk-slack-1",
            source_type="SLACK",
            source_id="slack/messages.json",
            source_path=tmp_path / "raw" / "slack" / "messages.json",
            source_ref="SL-0001",
            locator="",
            chunk_index=0,
            text="[#ops | 2026-04-04T09:00:00Z] Carol: Flagged SL-0001 anomaly for EMP-001.",
            token_count=11,
            timestamp="2026-04-04T09:00:00Z",
            metadata={"channel_name": "ops", "message_id": "SL-0001"},
        ),
    ]

    with HybridIndexer(
        embedder=embedder,
        qdrant=__import__("core.ingest", fromlist=["QdrantIndexWriter"]).QdrantIndexWriter(
            qdrant_path=qdrant_dir,
            collection_name="chunks",
            settings=settings,
        ),
        fts=FTSIndexWriter(db_path=fts_path, settings=settings),
    ) as indexer:
        indexer.index_chunks(chunks)

    manifest = ManifestStore(manifest_path=manifest_path, settings=settings)
    manifest.record_update(
        relative_path="docs/policy.pdf",
        sha256="sha-pdf",
        source_kind="pdf",
        chunk_count=1,
        size_bytes=1024,
    )
    manifest.record_update(
        relative_path="emails/emails.json",
        sha256="sha-email",
        source_kind="email",
        chunk_count=1,
        size_bytes=512,
    )
    manifest.record_update(
        relative_path="slack/messages.json",
        sha256="sha-slack",
        source_kind="slack",
        chunk_count=1,
        size_bytes=256,
    )
    return settings, embedder


def test_dense_search_and_metadata_filtering_closes_qdrant_cleanly(tmp_path: Path) -> None:
    from core.retrieval import DenseRetriever, build_qdrant_filter, normalize_filters

    settings, embedder = _build_cycle4_indexed_corpus(tmp_path)
    retriever = DenseRetriever(settings=settings, embedder=embedder)

    # Verify Filter(must=[...]) structure explicitly
    qfilter = build_qdrant_filter(
        normalize_filters(
            {
                "source_type": "DOC",
                "date_from": "2026-04-01",
                "date_to": "2026-04-05",
                "doc_type": "policy",
                "version": "2",
            }
        )
    )
    assert qfilter is not None and len(qfilter.must) == 4

    hits = retriever.search(
        "EMP-001 budget variance policy",
        top_k=5,
        filters={
            "source_type": "DOC",
            "date_from": "2026-04-01T00:00:00Z",
            "date_to": "2026-04-05T23:59:59Z",
            "doc_type": "policy",
            "version": "2",
        },
    )
    assert len(hits) == 1
    assert hits[0].chunk_id == "chunk-doc-pdf-1"
    assert hits[0].source_type == "PDF"
    assert hits[0].locator == "p3"
    assert "EMP-001 authorized Q1 budget variance" in hits[0].text
    assert hits[0].dense_rank == 1

    # Verify Qdrant client was closed cleanly (another QdrantClient can open without lock error)
    check_client = QdrantClient(path=str(settings.resolve_path(settings.qdrant_path)))
    try:
        assert check_client.collection_exists("chunks")
    finally:
        check_client.close()


def test_bm25_exact_id_lookup_special_chars_and_filters(tmp_path: Path) -> None:
    from core.retrieval import BM25Retriever, sanitize_fts5_query

    settings, _ = _build_cycle4_indexed_corpus(tmp_path)
    retriever = BM25Retriever(settings=settings)

    # Exact hyphenated IDs across text and source_ref
    emp_hits = retriever.search("EMP-001")
    assert {h.chunk_id for h in emp_hits} == {"chunk-doc-pdf-1", "chunk-email-1", "chunk-slack-1"}

    email_hits = retriever.search("EM-0001")
    assert [h.chunk_id for h in email_hits] == ["chunk-email-1"]

    slack_hits = retriever.search("SL-0001")
    assert [h.chunk_id for h in slack_hits] == ["chunk-slack-1"]

    # FTS5 operator / special-character safety (must never raise sqlite3.OperationalError)
    tricky_queries = [
        "",
        "   ",
        "---",
        '"unclosed quote',
        "AND OR NOT NEAR",
        "text:secret",
        "EMP-001* AND (override OR NOT invoice) ^2 +1 -bad",
        "invoice #4421 / $100% @alice",
    ]
    for raw in tricky_queries:
        res = retriever.search(raw)
        assert isinstance(res, list)
    assert sanitize_fts5_query("--- ??") is None

    # UTC date range + source_type filtering
    filtered = retriever.search(
        "runbook policy",
        filters={"source_type": "DOC", "date_from": "2026-04-01", "date_to": "2026-04-10"},
    )
    assert [h.chunk_id for h in filtered] == ["chunk-doc-pdf-1"]


def test_rrf_fusion_ranking_and_deduplication() -> None:
    from core.retrieval import RetrievedChunk, fuse_hybrid

    c1 = RetrievedChunk(
        chunk_id="c1",
        source_type="PDF",
        source_ref="a.pdf",
        locator="p1",
        text="Alpha chunk",
        score=0.9,
        dense_rank=1,
        dense_score=0.9,
    )
    c2 = RetrievedChunk(
        chunk_id="c2",
        source_type="PDF",
        source_ref="b.pdf",
        locator="p2",
        text="Beta chunk",
        score=0.8,
        dense_rank=2,
        dense_score=0.8,
    )
    c2_sparse = c2.model_copy(
        update={
            "score": 5.2,
            "dense_rank": None,
            "dense_score": None,
            "sparse_rank": 1,
            "sparse_score": 5.2,
        }
    )
    c3_sparse = RetrievedChunk(
        chunk_id="c3",
        source_type="EMAIL",
        source_ref="EM-0002",
        locator="",
        text="Gamma email",
        score=3.1,
        sparse_rank=2,
        sparse_score=3.1,
    )

    fused = fuse_hybrid([c1, c2, c1], [c2_sparse, c3_sparse], rrf_k=60)
    # c2 appears in both dense (#2) and sparse (#1) -> highest RRF score and deduplicated
    assert [hit.chunk_id for hit in fused] == ["c2", "c1", "c3"]
    assert fused[0].rrf_score == pytest.approx((1.0 / 62) + (1.0 / 61))
    assert fused[0].dense_rank == 2
    assert fused[0].sparse_rank == 1
    assert fused[1].rrf_score == pytest.approx(1.0 / 61)


def test_reranker_toggle_lazy_loading_and_errors() -> None:
    from core.retrieval import CrossEncoderReranker, RerankError, RetrievedChunk, apply_reranker

    chunks = [
        RetrievedChunk(
            chunk_id="c1",
            source_type="PDF",
            source_ref="a.pdf",
            locator="p1",
            text="First passage",
            score=0.5,
        ),
        RetrievedChunk(
            chunk_id="c2",
            source_type="PDF",
            source_ref="b.pdf",
            locator="p2",
            text="Second passage",
            score=0.4,
        ),
    ]

    load_calls = 0

    class _FakeCrossEncoder:
        def predict(self, pairs: Sequence[tuple[str, str]], **kwargs: object) -> list[float]:
            assert len(pairs) == 2
            return [0.15, 0.92]

    def _loader(model_name: str) -> _FakeCrossEncoder:
        nonlocal load_calls
        load_calls += 1
        assert model_name == "BAAI/bge-reranker-base"
        return _FakeCrossEncoder()

    reranker = CrossEncoderReranker(model_name="BAAI/bge-reranker-base", model_loader=_loader)
    assert not reranker.is_loaded

    # Disabled toggle bypasses without loading CrossEncoder
    disabled_cfg = RetrievalSettings(rerank=False)
    bypassed = apply_reranker("query", chunks, settings=disabled_cfg, reranker=reranker, top_k=2)
    assert [c.chunk_id for c in bypassed] == ["c1", "c2"]
    assert load_calls == 0
    assert not reranker.is_loaded

    # Enabled toggle loads lazily and reorders by rerank_score
    enabled_cfg = RetrievalSettings(rerank=True)
    reranked = apply_reranker("query", chunks, settings=enabled_cfg, reranker=reranker, top_k=2)
    assert load_calls == 1
    assert reranker.is_loaded
    assert [c.chunk_id for c in reranked] == ["c2", "c1"]
    assert reranked[0].rerank_score == pytest.approx(0.92)

    # Error chaining into RerankError
    broken = CrossEncoderReranker(
        model_name="broken/reranker",
        model_loader=lambda _: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    with pytest.raises(RerankError, match="Failed to load reranker model"):
        broken.rerank("query", chunks)


def test_query_transform_success_and_graceful_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import AIMessage

    from core.llm.exceptions import LLMConfigurationError
    from core.retrieval import rewrite_query

    class _FakeLLM:
        def __init__(self, content: str) -> None:
            self._content = content
            self.closed = False

        def invoke(self, prompt: str) -> AIMessage:
            return AIMessage(content=self._content)

        def close(self) -> None:
            self.closed = True

    fake_llm = _FakeLLM(
        '```json\n["EMP-001 budget variance", "policy v2 override authorization", '
        '"EMP-001 budget variance"]\n```'
    )
    monkeypatch.setattr("core.retrieval.query_transform.get_llm", lambda **kwargs: fake_llm)
    variants = rewrite_query("EMP-001 override")
    assert fake_llm.closed is True
    assert variants == [
        "EMP-001 override",
        "EMP-001 budget variance",
        "policy v2 override authorization",
    ]

    # Graceful fallback when LLM credentials/providers fail
    def _raise_config(**kwargs: object) -> object:
        raise LLMConfigurationError("Missing GEMINI_API_KEY")

    monkeypatch.setattr("core.retrieval.query_transform.get_llm", _raise_config)
    fallback = rewrite_query("EMP-001 override")
    assert fallback == ["EMP-001 override"]


def test_contract_tools_citations_catalog_smoke_and_non_raising_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from core.retrieval import (
        Evidence,
        ToolResult,
        cite,
        get_source_catalog,
        search_comms,
        search_documents,
    )
    from scripts.retrieval_smoke_check import main as retrieval_smoke_main

    # 1. Exact CTO citation formats
    assert cite("DOC", "docs/report.pdf", "p3") == "[DOC: docs/report.pdf#p3]"
    assert cite("DOC", "docs/memo.txt", "") == "[DOC: docs/memo.txt]"
    assert cite("SQL", "employees", "row_42") == "[SQL: employees:row_42]"
    assert cite("LOG", "app.log", "line_12") == "[LOG: app.log:line_12]"
    assert cite("EMAIL", "EM-0001") == "[EMAIL: EM-0001]"
    assert cite("SLACK", "SL-0001") == "[SLACK: SL-0001]"

    settings, embedder = _build_cycle4_indexed_corpus(tmp_path)
    monkeypatch.setenv("RETRIEVAL_QDRANT_PATH", settings.qdrant_path)
    monkeypatch.setenv("RETRIEVAL_QDRANT_COLLECTION", settings.qdrant_collection)
    monkeypatch.setenv("RETRIEVAL_FTS_SQLITE_PATH", settings.fts_sqlite_path)
    monkeypatch.setenv("RETRIEVAL_MANIFEST_PATH", settings.manifest_path)
    monkeypatch.setenv("RETRIEVAL_RERANK", "false")
    monkeypatch.setattr(
        "core.retrieval.dense.SentenceTransformerEmbedder",
        lambda settings=None: embedder,
    )
    monkeypatch.setattr(
        "core.retrieval.query_transform.get_llm",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("offline test")),
    )

    # 2. search_documents scoped to DOC
    doc_res = search_documents("EMP-001 budget variance", k=5)
    assert isinstance(doc_res, ToolResult)
    assert doc_res.tool == "search_documents"
    assert doc_res.ok is True
    assert doc_res.error is None
    assert len(doc_res.evidence) >= 1
    assert all(isinstance(ev, Evidence) for ev in doc_res.evidence)
    assert all(ev.source_type == "DOC" for ev in doc_res.evidence)
    assert doc_res.evidence[0].citation == "[DOC: docs/policy.pdf#p3]"
    assert doc_res.evidence[0].entities == ["EMP-001"]

    # Memo with no heading gets fallback section locator '#s1'
    memo_res = search_documents("quarterly planning", k=5, filters={"source_ref": "docs/memo.txt"})
    assert memo_res.ok is True
    assert len(memo_res.evidence) == 1
    assert memo_res.evidence[0].citation == "[DOC: docs/memo.txt#s1]"

    # 3. search_comms scoped to EMAIL + SLACK
    comms_res = search_comms("EMP-001", k=5)
    assert comms_res.tool == "search_comms"
    assert comms_res.ok is True
    assert {ev.source_type for ev in comms_res.evidence} == {"EMAIL", "SLACK"}
    assert {ev.citation for ev in comms_res.evidence} == {
        "[EMAIL: EM-0001]",
        "[SLACK: SL-0001]",
    }

    # 4. get_source_catalog backed by ManifestStore
    catalog = get_source_catalog()
    assert [entry["relative_path"] for entry in catalog] == [
        "docs/policy.pdf",
        "emails/emails.json",
        "slack/messages.json",
    ]
    assert [entry["source_type"] for entry in catalog] == ["DOC", "EMAIL", "SLACK"]

    # 5. Smoke check CLI succeeds on populated stores
    smoke_exit = retrieval_smoke_main(["--query", "EMP-001", "--k", "2"])
    assert smoke_exit == 0
    smoke_out = capsys.readouterr().out
    assert "Hybrid Retrieval Smoke Check" in smoke_out
    assert "[search_documents OK]" in smoke_out
    assert "[search_comms OK]" in smoke_out

    # 6. Non-raising error behavior on missing / corrupt stores & corrupt manifest
    corrupt_sqlite = tmp_path / "corrupt.sqlite"
    corrupt_sqlite.write_text("not a sqlite file", encoding="utf-8")
    corrupt_manifest = tmp_path / "corrupt_manifest.json"
    corrupt_manifest.write_text("{bad json", encoding="utf-8")

    monkeypatch.setenv("RETRIEVAL_QDRANT_PATH", str(tmp_path / "missing_qdrant"))
    monkeypatch.setenv("RETRIEVAL_FTS_SQLITE_PATH", str(corrupt_sqlite))
    monkeypatch.setenv("RETRIEVAL_MANIFEST_PATH", str(corrupt_manifest))

    err_doc = search_documents("EMP-001")
    assert err_doc.tool == "search_documents"
    assert err_doc.ok is False
    assert err_doc.evidence == []
    assert err_doc.error is not None

    err_comms = search_comms("EMP-001")
    assert err_comms.tool == "search_comms"
    assert err_comms.ok is False
    assert err_comms.evidence == []
    assert err_comms.error is not None

    assert get_source_catalog() == []


