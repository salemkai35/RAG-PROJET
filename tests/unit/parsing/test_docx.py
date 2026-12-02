"""Tests du parsing DOCX (fichiers générés avec python-docx)."""

from __future__ import annotations

import io

import pytest
from docx import Document

from contract_rag.parsing.docx import parse_docx
from contract_rag.parsing.types import ParsingError


def _bytes(document: object) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)  # type: ignore[attr-defined]
    return buffer.getvalue()


def test_ordre_titres_tableau_et_fusion() -> None:
    doc = Document()
    doc.add_heading("CHAPITRE I - Généralités", level=1)
    doc.add_heading("Article 1 - Objet", level=2)
    doc.add_paragraph("Le contrat porte sur des con\u00adtrat\u00a0travaux.")
    doc.add_paragraph("   ")
    table = doc.add_table(rows=3, cols=3)
    table.cell(0, 0).text = "Poste"
    table.cell(0, 1).text = "Montant | HT"
    table.cell(0, 2).text = "Note"
    table.cell(1, 0).merge(table.cell(1, 1)).text = "Fusionné"
    table.cell(1, 2).text = "x"
    table.cell(2, 0).text = "Total"
    table.cell(2, 1).text = "100"
    table.cell(2, 2).text = ""
    doc.add_paragraph("Après le tableau.")
    section = doc.sections[0]
    section.header.paragraphs[0].text = "EN-TETE IGNORE"
    section.footer.paragraphs[0].text = "PIED IGNORE"

    parsed = parse_docx(_bytes(doc))

    assert parsed.format == "docx"
    assert parsed.page_count is None
    assert [(b.kind, b.level) for b in parsed.blocks] == [
        ("heading", 1),
        ("heading", 2),
        ("paragraph", None),
        ("table", None),
        ("paragraph", None),
    ]
    assert all(b.page_no is None for b in parsed.blocks)
    assert parsed.blocks[0].text == "CHAPITRE I - Généralités"
    assert parsed.blocks[2].text == "Le contrat porte sur des contrat travaux."
    assert parsed.blocks[3].text.split("\n") == [
        "| Poste | Montant \\| HT | Note |",
        "| --- | --- | --- |",
        "| Fusionné |  | x |",
        "| Total | 100 |  |",
    ]
    assert parsed.blocks[4].text == "Après le tableau."
    assert all("IGNORE" not in b.text for b in parsed.blocks)


def test_style_titre_localise() -> None:
    doc = Document()
    styles = doc.styles
    style = styles.add_style("Titre 3", doc.styles["Normal"].type)
    paragraph = doc.add_paragraph("Sous-titre")
    paragraph.style = style
    doc.add_paragraph("Corps")
    parsed = parse_docx(_bytes(doc))
    assert (parsed.blocks[0].kind, parsed.blocks[0].level) == ("heading", 3)
    assert parsed.blocks[1].kind == "paragraph"


def test_tableau_vide_ignore() -> None:
    doc = Document()
    doc.add_table(rows=2, cols=2)
    doc.add_paragraph("Texte")
    parsed = parse_docx(_bytes(doc))
    assert [b.kind for b in parsed.blocks] == ["paragraph"]


def test_donnees_corrompues() -> None:
    with pytest.raises(ParsingError):
        parse_docx(b"PK\x03\x04pas un docx")
    with pytest.raises(ParsingError):
        parse_docx(b"")
