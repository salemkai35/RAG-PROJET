"""Extraction d'un DOCX dans l'ordre réel du corps (paragraphes et tableaux entrelacés)."""

from __future__ import annotations

import io
import re
from collections.abc import Iterator

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml.etree import _Element as XmlElement

from contract_rag.parsing.cleaning import normalize_text
from contract_rag.parsing.tables import rows_to_markdown
from contract_rag.parsing.types import Block, ParsedDocument, ParsingError

_HEADING_STYLE_RE = re.compile(r"(?:heading|titre)\D*?(\d+)\s*$", re.IGNORECASE)


def _iter_body_elements(parent: XmlElement) -> Iterator[XmlElement]:
    """Parcourt les paragraphes et tableaux, y compris dans les contrôles de contenu (w:sdt)."""
    for child in parent.iterchildren():
        if child.tag in (qn("w:p"), qn("w:tbl")):
            yield child
        elif child.tag == qn("w:sdt"):
            for content in child.iterchildren(qn("w:sdtContent")):
                yield from _iter_body_elements(content)


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    if style is None:
        return None
    for name in (style.name, style.style_id):
        match = _HEADING_STYLE_RE.search(name or "")
        if match:
            return max(1, int(match.group(1)))
    return None


def _table_to_markdown(table: Table) -> str:
    """Convertit un tableau en Markdown (cellules fusionnées dédupliquées, `|` échappé)."""
    rows: list[list[str]] = []
    seen_above: dict[int, object] = {}
    for row in table.rows:
        cells: list[str] = []
        previous_tc: object | None = None
        for col, cell in enumerate(row.cells):
            tc = cell._tc
            if tc is previous_tc or seen_above.get(col) is tc:
                cells.append("")
            else:
                cells.append(cell.text)
            seen_above[col] = tc
            previous_tc = tc
        rows.append(cells)
    return rows_to_markdown(rows)


def parse_docx(data: bytes) -> ParsedDocument:
    """Analyse un DOCX : titres par style, paragraphes et tableaux (Markdown) dans l'ordre.

    Les en-têtes et pieds de page sont ignorés.

    Raises:
        ParsingError: fichier illisible ou corrompu.
    """
    try:
        document = Document(io.BytesIO(data))
        body = document.element.body
        blocks: list[Block] = []
        for element in _iter_body_elements(body):
            if element.tag == qn("w:p"):
                paragraph = Paragraph(element, document)
                text = normalize_text(paragraph.text)
                if not text:
                    continue
                level = _heading_level(paragraph)
                if level is None:
                    blocks.append(Block("paragraph", text, None))
                else:
                    blocks.append(Block("heading", text, None, level))
            else:
                markdown = _table_to_markdown(Table(element, document))
                if markdown:
                    blocks.append(Block("table", markdown, None))
    except Exception as exc:
        raise ParsingError(f"DOCX illisible ou corrompu : {exc}") from exc
    return ParsedDocument("docx", blocks)
