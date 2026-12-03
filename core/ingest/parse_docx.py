"""Section-by-section DOCX extraction using python-docx with Markdown tables."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, ConfigDict, Field

from core.ingest.exceptions import DocumentParseError
from core.ingest.parse_pdf import table_to_markdown

_MULTI_BLANK_LINE_RE = re.compile(r"\n{3,}")
_HEADING_STYLE_RE = re.compile(r"^heading\s+(\d+)$", re.IGNORECASE)


class DocxSection(BaseModel):
    """Extracted content and heading-hierarchy locator for a single DOCX section."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    source_path: Path
    section_index: int = Field(ge=1)
    total_sections: int = Field(ge=1)
    heading: str = ""
    heading_level: int = Field(default=0, ge=0)
    heading_path: list[str] = Field(default_factory=list)
    locator: str = ""
    raw_text: str
    tables_markdown: list[str] = Field(default_factory=list)
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def _normalize_text(text: str) -> str:
    """Normalize line endings and excessive blank lines while preserving structure."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    collapsed = _MULTI_BLANK_LINE_RE.sub("\n\n", "\n".join(lines))
    return collapsed.strip()


def _detect_heading_level(paragraph: Paragraph) -> int | None:
    """Return 1-based heading level if paragraph is a DOCX heading, else None."""
    style = paragraph.style
    style_name = (style.name or "").strip() if style is not None and style.name else ""

    if style_name:
        match = _HEADING_STYLE_RE.match(style_name)
        if match:
            return max(1, int(match.group(1)))
        if style_name.lower() == "title":
            return 1

    # Fallback: check direct OOXML outlineLvl (<w:pPr><w:outlineLvl w:val="0"/></w:pPr>)
    p_pr = paragraph._p.pPr
    if p_pr is not None:
        outline_el = p_pr.find(qn("w:outlineLvl"))
        if outline_el is not None:
            val_str = outline_el.get(qn("w:val"))
            if val_str is not None and val_str.isdigit():
                val = int(val_str)
                if 0 <= val <= 8:
                    return val + 1

    return None


def _extract_table_content(table: Table) -> tuple[str | None, str | None]:
    """Return (markdown_table, fallback_plain_text) for a DOCX table."""
    raw_rows: list[list[str]] = []
    for row in table.rows:
        raw_rows.append([cell.text for cell in row.cells])

    md_table = table_to_markdown(raw_rows)
    if md_table is not None:
        return md_table, None

    # Preserve text from 1x1 layout boxes that table_to_markdown intentionally skips.
    flat_cells = [
        " ".join(cell.split())
        for row in raw_rows
        for cell in row
        if cell and cell.strip()
    ]
    if flat_cells:
        return None, "\n".join(flat_cells)
    return None, None


def _build_section_record(
    *,
    source_id: str,
    resolved_path: Path,
    section_index: int,
    total_sections: int,
    heading: str,
    heading_level: int,
    heading_path: list[str],
    raw_blocks: list[str],
    ordered_blocks: list[str],
    tables_markdown: list[str],
    doc_title: str | None,
    doc_author: str | None,
) -> DocxSection:
    locator = " > ".join(heading_path) or heading or f"s{section_index}"
    raw_text = _normalize_text("\n\n".join(raw_blocks))
    combined_text = _normalize_text("\n\n".join(ordered_blocks))

    metadata: dict[str, Any] = {
        "section_index": section_index,
        "total_sections": total_sections,
        "heading": heading,
        "heading_level": heading_level,
        "heading_path": list(heading_path),
        "locator": locator,
        "table_count": len(tables_markdown),
        "has_tables": bool(tables_markdown),
    }
    if doc_title:
        metadata["title"] = doc_title
    if doc_author:
        metadata["author"] = doc_author

    return DocxSection(
        source_id=source_id,
        source_path=resolved_path,
        section_index=section_index,
        total_sections=total_sections,
        heading=heading,
        heading_level=heading_level,
        heading_path=list(heading_path),
        locator=locator,
        raw_text=raw_text,
        tables_markdown=list(tables_markdown),
        text=combined_text,
        metadata=metadata,
    )


def parse_docx(
    docx_path: Path | str,
    *,
    source_id: str | None = None,
    skip_empty: bool = False,
) -> list[DocxSection]:
    """Extract DOCX content section-by-section, tracking heading hierarchy and tables.

    Tables are converted to GitHub-flavored Markdown in document order and never merged
    across heading boundaries.
    """
    path = Path(docx_path)
    if not path.exists():
        raise DocumentParseError(f"DOCX file does not exist: {path}")
    if not path.is_file():
        raise DocumentParseError(f"DOCX path is not a file: {path}")

    resolved_path = path.resolve()
    effective_source_id = source_id or path.name

    try:
        doc = Document(str(resolved_path))
        core_props = doc.core_properties
        doc_title = (core_props.title or "").strip() or None
        doc_author = (core_props.author or "").strip() or None

        heading_stack: list[tuple[int, str]] = []
        pending_sections: list[dict[str, Any]] = []

        current_heading = ""
        current_level = 0
        current_path: list[str] = []
        raw_blocks: list[str] = []
        ordered_blocks: list[str] = []
        tables_markdown: list[str] = []
        has_body_content = False

        def flush_current(*, force_heading_only: bool) -> None:
            nonlocal raw_blocks, ordered_blocks, tables_markdown, has_body_content
            if has_body_content or (force_heading_only and current_heading and not skip_empty):
                section_raw = list(raw_blocks)
                section_ordered = list(ordered_blocks)
                if current_heading:
                    section_raw = [current_heading, *section_raw]
                    section_ordered = [current_heading, *section_ordered]
                pending_sections.append(
                    {
                        "heading": current_heading,
                        "heading_level": current_level,
                        "heading_path": list(current_path),
                        "raw_blocks": section_raw,
                        "ordered_blocks": section_ordered,
                        "tables_markdown": list(tables_markdown),
                    }
                )
            raw_blocks = []
            ordered_blocks = []
            tables_markdown = []
            has_body_content = False

        for block in doc.iter_inner_content():
            if isinstance(block, Paragraph):
                para_text = _normalize_text(block.text)
                if not para_text:
                    continue

                heading_level = _detect_heading_level(block)
                if heading_level is not None:
                    # Flush previous section; keep bare parent headings only if not nesting deeper.
                    is_sibling_or_shallower = (
                        current_level > 0 and heading_level <= current_level
                    )
                    flush_current(force_heading_only=is_sibling_or_shallower)

                    while heading_stack and heading_stack[-1][0] >= heading_level:
                        heading_stack.pop()
                    heading_stack.append((heading_level, para_text))

                    current_heading = para_text
                    current_level = heading_level
                    current_path = [title for _, title in heading_stack]
                else:
                    raw_blocks.append(para_text)
                    ordered_blocks.append(para_text)
                    has_body_content = True
            elif isinstance(block, Table):
                md_table, fallback_text = _extract_table_content(block)
                if md_table is not None:
                    tables_markdown.append(md_table)
                    ordered_blocks.append(md_table)
                    has_body_content = True
                elif fallback_text is not None:
                    raw_blocks.append(fallback_text)
                    ordered_blocks.append(fallback_text)
                    has_body_content = True

        flush_current(force_heading_only=True)
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Failed to parse DOCX '{path}': {exc}") from exc

    if not pending_sections:
        return []

    total_sections = len(pending_sections)
    sections: list[DocxSection] = []
    for idx, item in enumerate(pending_sections, start=1):
        section = _build_section_record(
            source_id=effective_source_id,
            resolved_path=resolved_path,
            section_index=idx,
            total_sections=total_sections,
            heading=item["heading"],
            heading_level=item["heading_level"],
            heading_path=item["heading_path"],
            raw_blocks=item["raw_blocks"],
            ordered_blocks=item["ordered_blocks"],
            tables_markdown=item["tables_markdown"],
            doc_title=doc_title,
            doc_author=doc_author,
        )
        if skip_empty and not section.text:
            continue
        sections.append(section)

    return sections
