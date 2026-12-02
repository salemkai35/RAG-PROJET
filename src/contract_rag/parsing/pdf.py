"""Extraction d'un PDF (texte natif) avec détection des pages scannées."""

from __future__ import annotations

from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from pypdfium2._helpers.misc import PdfiumError

from contract_rag.parsing.cleaning import normalize_text, remove_repeated_lines
from contract_rag.parsing.structure import heading_level
from contract_rag.parsing.types import Block, PageInfo, ParsedDocument, ParsingError

OCR_MIN_CHARS = 20
"""Seuil (caractères non blancs) sous lequel une page est suspectée scannée. À calibrer."""

OCR_IMAGE_COVERAGE = 0.5
"""Couverture d'images à partir de laquelle une page quasi sans texte est jugée scannée."""


@dataclass(frozen=True, slots=True)
class _RawPage:
    text: str
    char_count: int
    image_coverage: float
    has_objects: bool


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


def _page_blocks(text: str, page_no: int) -> list[Block]:
    """Découpe le texte nettoyé d'une page en paragraphes et titres."""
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
        level = heading_level(stripped)
        if level is not None:
            flush()
            blocks.append(Block("heading", stripped, page_no, level))
        else:
            current.append(stripped)
    flush()
    return blocks


def parse_pdf(data: bytes) -> ParsedDocument:
    """Analyse un PDF : texte natif nettoyé par page, blocs et diagnostic OCR.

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

    cleaned = remove_repeated_lines([r.text for r in raws])
    pages: list[PageInfo] = []
    blocks: list[Block] = []
    for number, (raw, text) in enumerate(zip(raws, cleaned, strict=True), start=1):
        ocr = _needs_ocr(raw)
        page_text = "" if ocr else normalize_text(text)
        pages.append(PageInfo(number, page_text, raw.char_count, raw.image_coverage, ocr))
        if page_text:
            blocks.extend(_page_blocks(page_text, number))
    return ParsedDocument("pdf", blocks, page_count=len(pages), pages=pages)
