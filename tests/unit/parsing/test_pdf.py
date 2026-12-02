"""Tests du parsing PDF (PDF générés en mémoire avec reportlab)."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from contract_rag.parsing.pdf import parse_pdf
from contract_rag.parsing.types import ParsingError

_BODIES = [
    [
        "Entre les soussignés, il est convenu ce qui suit.",
        "ARTICLE 1 - Objet",
        "Le présent contrat a pour objet la construction d'un ouvrage.",
    ],
    [
        "Article 2 : Délais",
        "Le délai d'exécution est de douze mois à compter de l'ordre de service.",
    ],
    ["Article 3 - Pénalités", "Une pénalité de retard est appliquée par jour calendaire écoulé."],
]


def _text_pdf() -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    _, height = A4
    for number, lines in enumerate(_BODIES, start=1):
        pdf.setFont("Helvetica", 9)
        pdf.drawString(60, height - 40, "CONTRAT DE CONSTRUCTION - CONFIDENTIEL")
        pdf.setFont("Helvetica", 11)
        y = height - 120
        for line in lines:
            pdf.drawString(60, y, line)
            y -= 24
        pdf.setFont("Helvetica", 9)
        pdf.drawString(60, 40, f"Page {number} sur 3")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _scanned_pdf() -> bytes:
    image = Image.new("RGB", (400, 600), "white")
    draw = ImageDraw.Draw(image)
    for i in range(0, 600, 30):
        draw.line([(0, i), (400, 600 - i)], fill="black", width=3)
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    pdf.setFont("Helvetica", 11)
    pdf.drawString(60, height - 100, "Article 1 - Texte natif suffisamment long pour la page.")
    pdf.showPage()
    pdf.drawImage(ImageReader(image), 0, 0, width=width, height=height)
    pdf.showPage()
    pdf.showPage()  # page totalement vide
    pdf.save()
    return buffer.getvalue()


def test_pdf_texte_en_tetes_supprimes() -> None:
    parsed = parse_pdf(_text_pdf())
    assert parsed.format == "pdf"
    assert parsed.page_count == 3
    assert parsed.pages_needing_ocr == []
    for info in parsed.pages:
        assert info.char_count > 20
        assert info.image_coverage == 0.0
        assert "CONFIDENTIEL" not in info.text
        assert "Page" not in info.text
    all_text = "\n".join(b.text for b in parsed.blocks)
    assert "CONFIDENTIEL" not in all_text
    assert "sur 3" not in all_text

    headings = [(b.kind, b.text, b.page_no) for b in parsed.blocks if b.kind == "heading"]
    assert headings == [
        ("heading", "ARTICLE 1 - Objet", 1),
        ("heading", "Article 2 : Délais", 2),
        ("heading", "Article 3 - Pénalités", 3),
    ]
    paragraphs = [b for b in parsed.blocks if b.kind == "paragraph"]
    assert paragraphs[0].page_no == 1
    assert paragraphs[0].text.startswith("Entre les soussignés")
    assert paragraphs[-1].page_no == 3
    assert [b.page_no for b in parsed.blocks] == [1, 1, 1, 2, 2, 3, 3]


def test_page_image_detectee_ocr() -> None:
    parsed = parse_pdf(_scanned_pdf())
    assert parsed.page_count == 3
    native, scanned, empty = parsed.pages
    assert not native.needs_ocr
    assert scanned.needs_ocr
    assert scanned.char_count == 0
    assert scanned.image_coverage >= 0.9
    assert scanned.text == ""
    assert not empty.needs_ocr
    assert parsed.pages_needing_ocr == [2]
    assert all(b.page_no == 1 for b in parsed.blocks)


@pytest.mark.parametrize("data", [b"", b"%PDF-1.7 corrompu", b"pas un pdf du tout"])
def test_donnees_corrompues(data: bytes) -> None:
    with pytest.raises(ParsingError):
        parse_pdf(data)
