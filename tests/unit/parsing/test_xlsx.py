"""Tests du parsing XLSX (classeurs générés avec openpyxl)."""

from __future__ import annotations

import datetime as dt
import io
import logging

import pytest
from openpyxl import Workbook

from contract_rag.parsing import xlsx as xlsx_module
from contract_rag.parsing.tables import markdown_to_rows
from contract_rag.parsing.types import ParsingError
from contract_rag.parsing.xlsx import parse_xlsx


def _bytes(wb: Workbook) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _workbook() -> Workbook:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Bordereau"
    ws.append(["N°", "Désignation", "Unité", "Quantité", "PU HT", "Montant HT"])
    ws.append(["1", "Béton", "m3", 12, 1234.5, "=D2*E2"])
    ws.append(["2", "Acier", "kg", 1250.75, 3, 3752.25])
    ws.append([])
    ws.append([])
    ws.append(["Date de début", dt.datetime(2026, 3, 5), "Validé", True, "Soldé", False])
    ws.merge_cells("A8:C8")
    ws["A8"] = "Titre fusionné"
    ws["D8"] = "après"
    ws2 = wb.create_sheet("Planning")
    ws2.append(["Phase", "Durée"])
    ws2.append(["Gros oeuvre", 90])
    ws3 = wb.create_sheet("Secret")
    ws3.append(["caché"])
    ws3.sheet_state = "hidden"
    return wb


def test_feuilles_et_titres() -> None:
    parsed = parse_xlsx(_bytes(_workbook()))
    assert parsed.format == "xlsx"
    assert parsed.page_count is None
    assert parsed.pages == []
    headings = [b.text for b in parsed.blocks if b.kind == "heading"]
    assert headings == ["Bordereau", "Planning"]
    assert all(b.level == 1 and b.page_no is None for b in parsed.blocks if b.kind == "heading")
    assert "caché" not in "\n".join(b.text for b in parsed.blocks)


def test_zones_separees_par_lignes_vides() -> None:
    parsed = parse_xlsx(_bytes(_workbook()))
    kinds = [b.kind for b in parsed.blocks]
    assert kinds == ["heading", "table", "table", "heading", "table"]


def test_formats_francais() -> None:
    parsed = parse_xlsx(_bytes(_workbook()))
    first = markdown_to_rows(parsed.blocks[1].text)
    assert first[2] == ["2", "Acier", "kg", "1 250,75", "3", "3 752,25"]
    assert first[1][3] == "12"  # entier sans décimales
    assert first[1][4] == "1 234,50"
    second = markdown_to_rows(parsed.blocks[2].text)
    assert "05/03/2026" in second[0]
    assert "Oui" in second[0] and "Non" in second[0]


def test_formule_sans_cache_vide_et_journalisee(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=xlsx_module.__name__):
        parsed = parse_xlsx(_bytes(_workbook()))
    rows = markdown_to_rows(parsed.blocks[1].text)
    assert rows[1][5] == ""
    assert "1 cellule(s) formule sans valeur en cache" in caplog.text


def test_cellule_fusionnee_valeur_en_haut_a_gauche() -> None:
    parsed = parse_xlsx(_bytes(_workbook()))
    second = markdown_to_rows(parsed.blocks[2].text)
    assert sum(cell == "Titre fusionné" for row in second for cell in row) == 1


def test_colonnes_vides_ignorees() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws["A1"], ws["D1"] = "x", "y"
    ws["A2"], ws["D2"] = "1", "2"
    parsed = parse_xlsx(_bytes(wb))
    assert markdown_to_rows(parsed.blocks[1].text) == [["x", "y"], ["1", "2"]]


def test_trop_de_feuilles() -> None:
    wb = Workbook()
    for i in range(xlsx_module.MAX_SHEETS):
        wb.create_sheet(f"S{i}")  # 1 feuille par défaut + 50 = 51
    with pytest.raises(ParsingError):
        parse_xlsx(_bytes(wb))


def test_trop_de_cellules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xlsx_module, "MAX_NON_EMPTY_CELLS", 5)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for _ in range(3):
        ws.append(["a", "b", "c"])
    with pytest.raises(ParsingError):
        parse_xlsx(_bytes(wb))


@pytest.mark.parametrize("data", [b"", b"pas un xlsx", b"PK\x03\x04corrompu"])
def test_classeur_illisible(data: bytes) -> None:
    with pytest.raises(ParsingError):
        parse_xlsx(data)
