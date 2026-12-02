"""Tests du générateur de contrats fictifs (``tests/fixtures/fake_contracts.py``)."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from docx import Document

from tests.fixtures.fake_contracts import ContractSpec, generate_corpus


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[ContractSpec]]:
    """Corpus de 20 documents généré une seule fois pour le module."""
    out = tmp_path_factory.mktemp("corpus")
    return out, generate_corpus(out, n=20, seed=42)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _fr_decimal(text: str) -> Decimal:
    return Decimal(text.replace(" ", "").replace(" ", "").replace(",", "."))


def _pdf_page_text(path: Path, index: int) -> str:
    pdf = pdfium.PdfDocument(str(path))
    try:
        page = pdf[index]
        textpage = page.get_textpage()
        try:
            return str(textpage.get_text_range())
        finally:
            textpage.close()
            page.close()
    finally:
        pdf.close()


def test_corpus_repartition_et_manifeste(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    assert len(specs) == 20
    for spec in specs:
        assert (out / spec.filename).is_file()
    assert sum(s.format == "pdf" for s in specs) == 13
    assert sum(s.format == "docx" for s in specs) == 7
    avenants = [s for s in specs if s.kind == "avenant"]
    assert sorted(s.format for s in avenants) == ["docx", "pdf"]
    numbers = {s.number for s in specs}
    assert all(a.base_contract_number in numbers for a in avenants)
    assert sum(s.kind == "bordereau" for s in specs) == 1
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert [c["filename"] for c in manifest["contracts"]] == [s.filename for s in specs]
    assert all(c["sha256"] for c in manifest["contracts"])


def test_structure_des_articles(corpus: tuple[Path, list[ContractSpec]]) -> None:
    _, specs = corpus
    contrats = [s for s in specs if s.kind != "avenant"]
    for spec in contrats:
        assert all(re.fullmatch(r"\d+(\.\d+)?", a.number) for a in spec.articles)
        principaux = [a for a in spec.articles if "." not in a.number]
        assert 8 <= len(principaux) <= 15
        assert spec.amount_ht == spec.amount_ht.quantize(Decimal("0.01"))
    assert any(sum(len(p) for p in a.paragraphs) > 4000 for s in contrats for a in s.articles)
    assert any(a.number == "5.1" or "." in a.number for s in contrats for a in s.articles)
    assert any(a.chapter for s in contrats for a in s.articles)
    assert any("PREMIER" in a.heading_line for s in contrats for a in s.articles)
    assert any(a.heading_line.startswith("Art. ") for s in contrats for a in s.articles)


def test_determinisme(tmp_path: Path, corpus: tuple[Path, list[ContractSpec]]) -> None:
    _, first = corpus
    second = generate_corpus(tmp_path / "bis", n=20, seed=42)
    assert [(s.filename, s.sha256) for s in first] == [(s.filename, s.sha256) for s in second]
    autre = generate_corpus(tmp_path / "autre", n=20, seed=7)
    assert [s.sha256 for s in autre] != [s.sha256 for s in first]


def test_doublon_identique(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    dups = [s for s in specs if s.duplicate_of]
    assert len(dups) == 1
    dup = dups[0]
    origin = next(s for s in specs if s.filename == dup.duplicate_of)
    assert dup.filename != origin.filename
    assert dup.sha256 == origin.sha256
    assert (out / dup.filename).read_bytes() == (out / origin.filename).read_bytes()


def test_pdf_ouverts_et_pagination(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    for spec in (s for s in specs if s.format == "pdf"):
        assert spec.page_count is not None and spec.page_count >= (
            1 if spec.kind == "avenant" else 2
        )
        pdf = pdfium.PdfDocument(str(out / spec.filename))
        try:
            assert len(pdf) == spec.page_count
        finally:
            pdf.close()
        total = spec.page_count
        for i in range(total):
            if i + 1 in spec.scanned_pages:
                continue
            text = _norm(_pdf_page_text(out / spec.filename, i))
            assert "Document fictif" in text
            assert f"Page {i + 1} sur {total}" in text


def test_page_scannee_sans_texte_natif(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    scanned = [s for s in specs if s.scanned_pages]
    assert len(scanned) == 1
    spec = scanned[0]
    assert spec.format == "pdf" and len(spec.scanned_pages) == 1
    page = spec.scanned_pages[0]
    assert 1 < page < (spec.page_count or 0)
    assert _pdf_page_text(out / spec.filename, page - 1).strip() == ""
    assert _pdf_page_text(out / spec.filename, page - 2).strip() != ""
    assert _pdf_page_text(out / spec.filename, page).strip() != ""
    texte = _norm(_pdf_page_text(out / spec.filename, 0))
    assert spec.number in texte


def test_titres_pdf_presents_dans_le_texte(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    spec = next(
        s for s in specs if s.format == "pdf" and s.kind == "contrat" and not s.scanned_pages
    )
    pdf = pdfium.PdfDocument(str(out / spec.filename))
    try:
        full = _norm(" ".join(str(p.get_textpage().get_text_range()) for p in pdf))
    finally:
        pdf.close()
    assert all(_norm(a.heading_line) in full for a in spec.articles)


def test_docx_ouverts_avec_titres(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    for spec in (s for s in specs if s.format == "docx"):
        doc = Document(str(out / spec.filename))
        h2 = [p.text for p in doc.paragraphs if p.style is not None and p.style.name == "Heading 2"]
        h1 = [p.text for p in doc.paragraphs if p.style is not None and p.style.name == "Heading 1"]
        assert h2 == [a.heading_line for a in spec.articles]
        assert h1 == [a.chapter for a in spec.articles if a.chapter]


def test_bordereau_coherent(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out, specs = corpus
    spec = next(s for s in specs if s.kind == "bordereau")
    assert spec.format == "docx" and len(spec.bordereau) >= 8
    doc = Document(str(out / spec.filename))
    assert len(doc.tables) == 1
    table = doc.tables[0]
    assert table.style is not None and table.style.name == "Table Grid"
    header = [c.text for c in table.rows[0].cells]
    assert header == ["N°", "Désignation", "Unité", "Quantité", "PU HT", "Montant HT"]
    total = Decimal("0")
    for row in table.rows[1:]:
        cells = [c.text for c in row.cells]
        if not cells[0]:
            assert cells[1] == "TOTAL HT"
            assert _fr_decimal(cells[5]) == total == spec.amount_ht
            continue
        qty, price, amount = _fr_decimal(cells[3]), _fr_decimal(cells[4]), _fr_decimal(cells[5])
        assert (qty * price).quantize(Decimal("0.01")) == amount
        total += amount
    assert total == sum((r.amount for r in spec.bordereau), Decimal("0"))
