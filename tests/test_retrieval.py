"""Unit tests for Developer A ingestion & retrieval modules (Cycle 1)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf
import pytest

from core.ingest.config import DEFAULT_CONFIG_PATH, RetrievalSettings, load_retrieval_settings
from core.ingest.detect import detect_sources
from core.ingest.exceptions import (
    DocumentParseError,
    IngestConfigurationError,
    IngestError,
    SourceDetectionError,
)
from core.ingest.parse_pdf import parse_pdf, table_to_markdown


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
