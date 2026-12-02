"""Rendu d'une page PDF en image PNG (entrée de l'OCR)."""

from __future__ import annotations

import io

import pypdfium2 as pdfium

from contract_rag.parsing.types import ParsingError

DEFAULT_DPI = 300
_MAX_PIXELS = 10_000 * 10_000


def render_page_png(data: bytes, page_no: int, *, dpi: int = DEFAULT_DPI) -> bytes:
    """Page ``page_no`` (1..n) rendue en niveaux de gris, au format PNG."""
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise ParsingError(f"PDF illisible : {exc}") from exc
    try:
        if not 1 <= page_no <= len(pdf):
            raise ParsingError(f"page {page_no} hors limites (1..{len(pdf)})")
        page = pdf[page_no - 1]
        try:
            width, height = page.get_size()
            scale = dpi / 72
            if width * scale * height * scale > _MAX_PIXELS:
                scale = (_MAX_PIXELS / (width * height)) ** 0.5
            bitmap = page.render(scale=scale, grayscale=True)
            try:
                image = bitmap.to_pil()
                buffer = io.BytesIO()
                image.save(buffer, format="PNG", optimize=True)
                return buffer.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf.close()
