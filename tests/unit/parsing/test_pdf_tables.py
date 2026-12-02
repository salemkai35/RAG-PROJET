"""Tests des tableaux de PDF numériques (PDF générés avec reportlab)."""

from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from contract_rag.parsing.pdf import parse_pdf
from contract_rag.parsing.tables import markdown_to_rows

_ROWS = [
    ["N°", "Désignation", "Unité", "Quantité", "PU HT", "Montant HT"],
    ["1.1", "Terrassement en grande masse", "m3", "1 250,00", "850,00", "1 062 500,00"],
    ["1.2", "Béton de propreté", "m3", "75,50", "12 400,00", "936 200,00"],
    ["1.3", "Armatures HA", "kg", "12", "310,75", "3 729,00"],
]


def _bordereau_pdf(*, with_borders: bool = True) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)
    styles = getSampleStyleSheet()
    table = Table(_ROWS)
    if with_borders:
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    story = [
        Paragraph("Les travaux sont rémunérés selon le bordereau ci-dessous.", styles["Normal"]),
        Spacer(1, 20),
        table,
        Spacer(1, 20),
        Paragraph(
            "Les prix sont fermes et non révisables pour la durée du chantier.", styles["Normal"]
        ),
    ]
    doc.build(story)
    return buffer.getvalue()


def test_ordre_paragraphe_table_paragraphe() -> None:
    parsed = parse_pdf(_bordereau_pdf())
    assert [b.kind for b in parsed.blocks] == ["paragraph", "table", "paragraph"]
    assert all(b.page_no == 1 for b in parsed.blocks)
    assert "bordereau ci-dessous" in parsed.blocks[0].text
    assert "fermes et non révisables" in parsed.blocks[2].text


def test_valeurs_dans_le_markdown() -> None:
    table = parse_pdf(_bordereau_pdf()).blocks[1]
    rows = markdown_to_rows(table.text)
    assert rows[0] == _ROWS[0]
    assert rows[1:] == _ROWS[1:]
    assert "1 062 500,00" in table.text


def test_pas_de_doublon_texte_tableau() -> None:
    parsed = parse_pdf(_bordereau_pdf())
    paragraphs = "\n".join(b.text for b in parsed.blocks if b.kind == "paragraph")
    for needle in ("Terrassement", "1 062 500,00", "Armatures", "PU HT"):
        assert needle not in paragraphs
    assert "Terrassement" in parsed.pages[0].text  # le texte de page garde le tableau


def test_pageinfo_inchange() -> None:
    parsed = parse_pdf(_bordereau_pdf())
    assert parsed.page_count == 1
    assert not parsed.pages[0].needs_ocr
    assert parsed.pages[0].char_count > 100


def test_sans_bordures_pas_de_faux_tableau_sur_de_la_prose() -> None:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)
    styles = getSampleStyleSheet()
    doc.build([Paragraph("Article 1 - Objet du contrat de travaux. " * 20, styles["Normal"])])
    parsed = parse_pdf(buffer.getvalue())
    assert all(b.kind != "table" for b in parsed.blocks)


def test_tableau_sur_deux_pages_un_bloc_par_page() -> None:
    rows = [_ROWS[0]] + [[f"2.{i}", f"Poste {i}", "u", "10,00", "5,00", "50,00"] for i in range(90)]
    buffer = io.BytesIO()
    table = Table(rows, repeatRows=1)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(buffer, pagesize=A4).build([table])
    parsed = parse_pdf(buffer.getvalue())
    tables = [b for b in parsed.blocks if b.kind == "table"]
    assert (parsed.page_count or 0) >= 2
    assert len(tables) == parsed.page_count
    assert [b.page_no for b in tables] == list(range(1, len(tables) + 1))
