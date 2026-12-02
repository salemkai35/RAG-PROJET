"""Extraction d'un PDF (texte natif, tableaux) avec détection des pages scannées."""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from typing import Any

import pdfplumber
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from pypdfium2._helpers.misc import PdfiumError

from contract_rag.parsing.cleaning import (
    TABLE_MARKER_PREFIX,
    is_table_marker,
    normalize_text,
    remove_repeated_lines,
)
from contract_rag.parsing.structure import heading_level
from contract_rag.parsing.tables import rows_to_markdown
from contract_rag.parsing.types import Block, PageInfo, ParsedDocument, ParsingError

logger = logging.getLogger(__name__)

OCR_MIN_CHARS = 20
"""Seuil (caractères non blancs) sous lequel une page est suspectée scannée. À calibrer."""

OCR_IMAGE_COVERAGE = 0.5
"""Couverture d'images à partir de laquelle une page quasi sans texte est jugée scannée."""

TABLE_LINES_MIN_ROWS = 2
TABLE_LINES_MIN_COLS = 2
"""Taille minimale (lignes, colonnes) d'un tableau détecté par ses traits (bordures)."""

TABLE_TEXT_MIN_ROWS = 3
TABLE_TEXT_MIN_COLS = 3
TABLE_TEXT_MIN_FILL = 0.6
TABLE_TEXT_MAX_COLS = 12
TABLE_TEXT_MIN_NUMERIC = 0.25
"""Garde-fous du repli « text » : taille minimale, taux de cellules remplies, colonnes
bornées et part de cellules numériques (quantités, prix), car cette stratégie (alignement
du texte) produit facilement de faux tableaux sur de la prose justifiée."""

_NUMERIC_CELL_RE = re.compile(r"^[-+]?\d[\d\s.,]*(?:%|\s?\w{0,3})?$")

_LINES_SETTINGS: dict[str, Any] = {
    "vertical_strategy": "lines",
    "horizontal_strategy": "lines",
}
_TEXT_SETTINGS: dict[str, Any] = {
    "vertical_strategy": "text",
    "horizontal_strategy": "text",
}


@dataclass(frozen=True, slots=True)
class _RawPage:
    text: str
    char_count: int
    image_coverage: float
    has_objects: bool


@dataclass(frozen=True, slots=True)
class _PageTables:
    """Texte d'une page avec lignes repères de tableaux, et tableaux Markdown associés."""

    text: str
    tables: list[str]


def _extract_page(page: pdfium.PdfPage) -> _RawPage:
    textpage = page.get_textpage()
    try:
        text = textpage.get_text_bounded()
    finally:
        textpage.close()
    char_count = sum(1 for ch in text if not ch.isspace())

    width, height = page.get_size()
    page_area = float(width) * float(height)
    image_area = 0.0
    has_objects = False
    for obj in page.get_objects(max_depth=15):
        if obj.type == pdfium_raw.FPDF_PAGEOBJ_TEXT:
            continue
        has_objects = True
        if obj.type == pdfium_raw.FPDF_PAGEOBJ_IMAGE and page_area > 0:
            left, bottom, right, top = obj.get_bounds()
            visible_w = max(0.0, min(right, width) - max(left, 0.0))
            visible_h = max(0.0, min(top, height) - max(bottom, 0.0))
            image_area += visible_w * visible_h
    coverage = min(1.0, image_area / page_area) if page_area > 0 else 0.0
    return _RawPage(text, char_count, coverage, has_objects)


def _needs_ocr(raw: _RawPage) -> bool:
    """Page scannée : (presque) pas de texte natif mais des images ou d'autres objets."""
    if raw.char_count >= OCR_MIN_CHARS:
        return False
    return raw.image_coverage >= OCR_IMAGE_COVERAGE or raw.has_objects


def _cells(rows: list[list[str | None]]) -> list[list[str]]:
    return [[cell or "" for cell in row] for row in rows]


def _is_plausible(
    rows: list[list[str]], *, min_rows: int, min_cols: int, min_fill: float, text_mode: bool
) -> bool:
    width = max((len(r) for r in rows), default=0)
    if len(rows) < min_rows or width < min_cols:
        return False
    total = sum(len(r) for r in rows)
    filled = [c.strip() for r in rows for c in r if c.strip()]
    if total == 0 or len(filled) / total < min_fill:
        return False
    if text_mode:
        numeric = sum(1 for c in filled if _NUMERIC_CELL_RE.match(c))
        return width <= TABLE_TEXT_MAX_COLS and numeric / len(filled) >= TABLE_TEXT_MIN_NUMERIC
    return True


def _find_tables(page: Any) -> list[tuple[tuple[float, float, float, float], str]]:
    """Détecte les tableaux d'une page pdfplumber : (bbox, Markdown), triés de haut en bas.

    Stratégie « lines » d'abord (tableaux avec bordures : fiable, très peu de faux positifs).
    Le repli « text » (alignement du texte) n'est tenté que si AUCUN tableau à traits n'est
    trouvé, avec des garde-fous stricts (>= 3 lignes, >= 3 colonnes, >= 60 % de cellules
    remplies, cellules numériques) pour éviter de transformer de la prose en tableau.
    """
    found: list[tuple[tuple[float, float, float, float], str]] = []
    line_tables = page.find_tables(_LINES_SETTINGS)
    if line_tables:
        candidates = [(t, TABLE_LINES_MIN_ROWS, TABLE_LINES_MIN_COLS, 0.0) for t in line_tables]
    else:
        candidates = [
            (t, TABLE_TEXT_MIN_ROWS, TABLE_TEXT_MIN_COLS, TABLE_TEXT_MIN_FILL)
            for t in page.find_tables(_TEXT_SETTINGS)
        ]
    for table, min_rows, min_cols, min_fill in candidates:
        rows = _cells(table.extract())
        if not _is_plausible(
            rows, min_rows=min_rows, min_cols=min_cols, min_fill=min_fill, text_mode=not line_tables
        ):
            continue
        markdown = rows_to_markdown(rows)
        if markdown:
            x0, top, x1, bottom = table.bbox
            found.append(((float(x0), float(top), float(x1), float(bottom)), markdown))
    found.sort(key=lambda item: item[0][1])
    return found


def _extract_page_with_tables(page: Any) -> _PageTables | None:
    """Texte de la page découpé autour des tableaux (repères), ou None si aucun tableau.

    Le texte situé hors des zones de tableau est relu avec pdfplumber par bandes
    horizontales (au-dessus, entre et au-dessous des tableaux) : les mots du tableau ne sont
    donc jamais dupliqués dans le texte et l'ordre vertical de lecture est conservé.
    """
    tables = _find_tables(page)
    if not tables:
        return None
    page_x0, page_top, page_x1, page_bottom = (float(v) for v in page.bbox)
    parts: list[str] = []
    markdowns: list[str] = []
    cursor = page_top
    for (_, top, _, bottom), markdown in tables:
        top = max(top, cursor)
        if bottom <= top:  # tableau chevauchant le précédent : ignoré
            continue
        if top - cursor >= 1.0:
            parts.append(page.crop((page_x0, cursor, page_x1, top)).extract_text() or "")
        parts.append(f"{TABLE_MARKER_PREFIX}{len(markdowns)}")
        markdowns.append(markdown)
        cursor = min(bottom, page_bottom)
    if page_bottom - cursor >= 1.0:
        parts.append(page.crop((page_x0, cursor, page_x1, page_bottom)).extract_text() or "")
    return _PageTables("\n".join(parts), markdowns)


def _plumber_tables(data: bytes, raws: list[_RawPage], ocr: list[bool]) -> list[_PageTables | None]:
    """Tableaux par page (None : pas de tableau, page scannée ou échec pdfplumber)."""
    results: list[_PageTables | None] = [None] * len(raws)
    if all(ocr):
        return results
    try:
        plumber = pdfplumber.open(io.BytesIO(data))
    except Exception:
        logger.warning("pdfplumber ne peut pas ouvrir le PDF : tableaux ignorés", exc_info=True)
        return results
    try:
        for index, scanned in enumerate(ocr):
            if scanned:
                continue
            try:
                page = plumber.pages[index]
                try:
                    results[index] = _extract_page_with_tables(page)
                finally:
                    page.close()
            except Exception:
                logger.warning(
                    "Échec de la détection des tableaux (page %d) : texte pypdfium2 conservé",
                    index + 1,
                    exc_info=True,
                )
    finally:
        plumber.close()
    return results


def _marker_index(line: str) -> int | None:
    suffix = line[len(TABLE_MARKER_PREFIX) :]
    return int(suffix) if suffix.isdigit() else None


def _page_blocks(text: str, page_no: int, tables: list[str] | None = None) -> list[Block]:
    """Découpe le texte nettoyé d'une page en paragraphes, titres et tableaux.

    Les lignes repères de tableau (`TABLE_MARKER_PREFIX` + indice) sont remplacées par un
    bloc `table` contenant le Markdown correspondant.
    """
    blocks: list[Block] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            blocks.append(Block("paragraph", "\n".join(current), page_no))
            current.clear()

    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if is_table_marker(stripped):
            flush()
            index = _marker_index(stripped)
            if tables is not None and index is not None and index < len(tables):
                blocks.append(Block("table", tables[index], page_no))
            continue
        level = heading_level(stripped)
        if level is not None:
            flush()
            blocks.append(Block("heading", stripped, page_no, level))
        else:
            current.append(stripped)
    flush()
    return blocks


def _page_text_with_tables(text: str, tables: list[str]) -> str:
    """Texte de la page où chaque repère est remplacé par son tableau Markdown."""
    lines: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        index = _marker_index(stripped) if is_table_marker(stripped) else None
        if index is not None and index < len(tables):
            lines.append(tables[index])
        elif not is_table_marker(stripped):
            lines.append(line)
    return "\n".join(lines)


def parse_pdf(data: bytes) -> ParsedDocument:
    """Analyse un PDF : texte natif nettoyé par page, tableaux, blocs et diagnostic OCR.

    Les tableaux des pages numériques sont détectés avec pdfplumber et émis comme blocs
    `table` (Markdown) à leur position verticale ; leur texte est retiré des paragraphes.
    Un tableau s'étendant sur plusieurs pages donne un bloc par page (pas de fusion).

    Raises:
        ParsingError: PDF corrompu, illisible ou protégé par mot de passe.
    """
    try:
        document = pdfium.PdfDocument(data)
    except (PdfiumError, ValueError, TypeError) as exc:
        raise ParsingError(f"PDF illisible, corrompu ou chiffré : {exc}") from exc

    raws: list[_RawPage] = []
    try:
        for index in range(len(document)):
            page = document[index]
            try:
                raws.append(_extract_page(page))
            finally:
                page.close()
    except PdfiumError as exc:
        raise ParsingError(f"Échec de lecture du PDF : {exc}") from exc
    finally:
        document.close()

    ocr_flags = [_needs_ocr(raw) for raw in raws]
    plumber_pages = _plumber_tables(data, raws, ocr_flags)
    raw_texts = [
        p.text if p is not None else raw.text for raw, p in zip(raws, plumber_pages, strict=True)
    ]
    cleaned = remove_repeated_lines(raw_texts)

    pages: list[PageInfo] = []
    blocks: list[Block] = []
    for number, (raw, text, ocr, found) in enumerate(
        zip(raws, cleaned, ocr_flags, plumber_pages, strict=True), start=1
    ):
        page_text = "" if ocr else normalize_text(text)
        tables = found.tables if found is not None else None
        info_text = _page_text_with_tables(page_text, tables) if tables else page_text
        pages.append(PageInfo(number, info_text, raw.char_count, raw.image_coverage, ocr))
        if page_text:
            blocks.extend(_page_blocks(page_text, number, tables))
    return ParsedDocument("pdf", blocks, page_count=len(pages), pages=pages)
