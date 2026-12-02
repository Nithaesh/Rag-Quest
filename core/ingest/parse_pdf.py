"""Page-by-page PDF extraction using PyMuPDF and pdfplumber Markdown tables."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pdfplumber
import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from core.ingest.exceptions import DocumentParseError

_MULTI_BLANK_LINE_RE = re.compile(r"\n{3,}")


class PDFPage(BaseModel):
    """Extracted content and citation locator for a single PDF page."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    source_path: Path
    page_number: int = Field(ge=1)
    total_pages: int = Field(ge=1)
    locator: str
    raw_text: str
    tables_markdown: list[str] = Field(default_factory=list)
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def _normalize_page_text(text: str) -> str:
    """Normalize line endings and excessive blank lines while preserving page structure."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    collapsed = _MULTI_BLANK_LINE_RE.sub("\n\n", "\n".join(lines))
    return collapsed.strip()


def _clean_table_cell(cell: Any) -> str:
    if cell is None:
        return ""
    return " ".join(str(cell).split()).replace("|", "\\|")


def table_to_markdown(raw_table: list[list[Any]]) -> str | None:
    """Format an extracted pdfplumber table as GitHub-flavored Markdown."""
    cleaned_rows: list[list[str]] = []
    for row in raw_table:
        if not row:
            continue
        cleaned = [_clean_table_cell(cell) for cell in row]
        if any(cleaned):
            cleaned_rows.append(cleaned)

    if not cleaned_rows:
        return None

    max_cols = max(len(row) for row in cleaned_rows)
    if max_cols == 0 or (len(cleaned_rows) == 1 and max_cols == 1):
        return None

    padded_rows = [row + [""] * (max_cols - len(row)) for row in cleaned_rows]
    header = "| " + " | ".join(padded_rows[0]) + " |"
    separator = "| " + " | ".join(["---"] * max_cols) + " |"
    body = ["| " + " | ".join(row) + " |" for row in padded_rows[1:]]
    return "\n".join([header, separator, *body])


def _compose_page_text(raw_text: str, tables_markdown: list[str]) -> str:
    if raw_text and tables_markdown:
        return f"{raw_text}\n\n" + "\n\n".join(tables_markdown)
    if raw_text:
        return raw_text
    if tables_markdown:
        return "\n\n".join(tables_markdown)
    return ""


def parse_pdf(
    pdf_path: Path | str,
    *,
    source_id: str | None = None,
    skip_empty: bool = False,
) -> list[PDFPage]:
    """Extract PDF content strictly page-by-page without merging across pages.

    Uses PyMuPDF for page text extraction with 1-indexed ``locator="p<page>"`` and
    ``pdfplumber`` for Markdown table extraction on each page.
    """
    path = Path(pdf_path)
    if not path.exists():
        raise DocumentParseError(f"PDF file does not exist: {path}")
    if not path.is_file():
        raise DocumentParseError(f"PDF path is not a file: {path}")

    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    pages: list[PDFPage] = []
    try:
        with pymupdf.open(resolved_path) as doc:
            if doc.needs_pass:
                raise DocumentParseError(f"PDF is password-protected: {path}")

            total_pages = doc.page_count
            if total_pages == 0:
                return []

            doc_meta = doc.metadata or {}
            doc_title = (doc_meta.get("title") or "").strip() or None
            doc_author = (doc_meta.get("author") or "").strip() or None

            with pdfplumber.open(resolved_path) as plumber_pdf:
                for page_index in range(total_pages):
                    page_number = page_index + 1
                    locator = f"p{page_number}"

                    pymupdf_page = doc.load_page(page_index)
                    raw_text = _normalize_page_text(pymupdf_page.get_text("text") or "")

                    tables_markdown: list[str] = []
                    if page_index < len(plumber_pdf.pages):
                        extracted_tables = plumber_pdf.pages[page_index].extract_tables() or []
                        for raw_table in extracted_tables:
                            md_table = table_to_markdown(raw_table)
                            if md_table is not None:
                                tables_markdown.append(md_table)

                    combined_text = _compose_page_text(raw_text, tables_markdown)
                    if skip_empty and not combined_text:
                        continue

                    metadata: dict[str, Any] = {
                        "page_number": page_number,
                        "total_pages": total_pages,
                        "locator": locator,
                        "table_count": len(tables_markdown),
                        "has_tables": bool(tables_markdown),
                    }
                    if doc_title:
                        metadata["title"] = doc_title
                    if doc_author:
                        metadata["author"] = doc_author

                    pages.append(
                        PDFPage(
                            source_id=effective_source_id,
                            source_path=resolved_path,
                            page_number=page_number,
                            total_pages=total_pages,
                            locator=locator,
                            raw_text=raw_text,
                            tables_markdown=tables_markdown,
                            text=combined_text,
                            metadata=metadata,
                        )
                    )
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Failed to parse PDF '{path}': {exc}") from exc

    return pages
