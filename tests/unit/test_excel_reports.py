"""Tests des exports Excel (relecture avec openpyxl)."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from openpyxl import load_workbook

from contract_rag.comparison.types import (
    BordereauComparison,
    Deviation,
    DocumentRef,
    ExchangeRate,
    FactValue,
    FieldCell,
    FieldComparison,
    FieldRow,
    LineComparison,
    PriceLine,
)
from contract_rag.reporting.excel import (
    DISCLAIMER,
    ReportMeta,
    bordereau_comparison_xlsx,
    fields_comparison_xlsx,
)

D = Decimal
EVIL = '=HYPERLINK("http://evil.example","clic")'

META = ReportMeta(
    title="Rapport de test",
    generated_by="alice",
    generated_at=datetime(2026, 12, 2, 10, 30, tzinfo=UTC),
    parameters={"Référence": "A", "Devise": "DZD"},
)
RATE = ExchangeRate("EUR", "DZD", D("145.1234"), date(2026, 12, 2), "Banque d'Algérie")


def _doc(name: str) -> DocumentRef:
    return DocumentRef(uuid.uuid4(), name, f"{name}.pdf")


def _fact(
    doc: DocumentRef, field: str, text: str, num: Decimal | None, unit: str | None, quote: str
) -> FactValue:
    return FactValue(
        doc.document_id,
        field,
        text,
        num,
        None,
        unit,
        "explicit",
        0.9,
        "validated",
        3,
        "12.1",
        quote,
    )


def _dev(abs_: str | None, rel: str | None) -> Deviation:
    return Deviation(D(abs_) if abs_ else None, D(rel) if rel else None, abs_ is not None)


def _fields() -> tuple[FieldComparison, list[DocumentRef]]:
    docs = [_doc("ref"), _doc("autre"), _doc("tiers")]
    ref, b, c = docs
    rows = [
        FieldRow(
            "amount",
            "Montant du marché",
            [
                FieldCell(
                    ref.document_id,
                    _fact(ref, "amount", "1 000 000,00 DZD", D("1000000.00"), "DZD", "q1"),
                    D("1000000.00"),
                    "DZD",
                    None,
                    False,
                ),
                FieldCell(
                    b.document_id,
                    _fact(b, "amount", "10 000,00 EUR", D("10000.00"), "EUR", "q2"),
                    D("1451234.00"),
                    "DZD",
                    _dev("451234.00", "45.12"),
                    False,
                ),
                FieldCell(
                    c.document_id,
                    _fact(c, "amount", "950 000,00 DZD", D("950000.00"), "DZD", "q3"),
                    D("950000.00"),
                    "DZD",
                    _dev("-50000.00", "-5.00"),
                    True,
                ),
            ],
        ),
        FieldRow(
            "duration",
            "Délai",
            [
                FieldCell(
                    ref.document_id,
                    _fact(ref, "duration", "6 mois", D("6"), "mois", "q4"),
                    D("180"),
                    "jours",
                    None,
                    True,
                ),
                FieldCell(
                    b.document_id,
                    _fact(b, "duration", "190 jours", D("190"), "jours", "q5"),
                    D("190"),
                    "jours",
                    _dev("10", "5.56"),
                    False,
                ),
                FieldCell(c.document_id, None, None, None, None, False),
            ],
        ),
        FieldRow(
            "penalty",
            "Pénalité",
            [
                FieldCell(
                    ref.document_id,
                    _fact(ref, "penalty", "1 %", D("1"), "%", "q6"),
                    D("1"),
                    "%",
                    None,
                    False,
                ),
                FieldCell(
                    b.document_id,
                    _fact(b, "penalty", "0,5 %", D("0.5"), "%", "q7"),
                    D("0.5"),
                    "%",
                    _dev("-0.5", "-50.00"),
                    False,
                ),
                FieldCell(c.document_id, None, None, None, None, False),
            ],
        ),
        FieldRow(
            "object",
            "Objet",
            [
                FieldCell(
                    ref.document_id,
                    _fact(ref, "object", "Travaux", None, None, "Objet : travaux"),
                    None,
                    None,
                    None,
                    False,
                ),
                FieldCell(
                    b.document_id,
                    _fact(b, "object", EVIL, None, None, "+cmd|' /C calc'!A0"),
                    None,
                    None,
                    Deviation(None, None, False, "texte"),
                    True,
                ),
                FieldCell(c.document_id, None, None, None, None, False),
            ],
        ),
    ]
    cmp = FieldComparison(
        ref.document_id, docs, rows, [RATE], ["Durée approximée : 1 mois = 30 jours"]
    )
    return cmp, docs


def _line(code: str | None, des: str, qty: str, pu: str, amt: str) -> PriceLine:
    return PriceLine(code, des, "m2", D(qty), D(pu), D(amt), "DZD", 1, "ok")


def _bordereau() -> BordereauComparison:
    da, db = _doc("A"), _doc("B")
    dq = _dev("5", "50.00")
    lines = [
        LineComparison(
            "code",
            None,
            _line("1.1", "Béton", "10", "100.00", "1000.00"),
            _line("1.1", "Béton", "15", "110.00", "1650.00"),
            "m2",
            "m2",
            dq,
            _dev("10.00", "10.00"),
            _dev("650.00", "65.00"),
        ),
        LineComparison(
            "designation",
            0.91,
            _line(None, "Terrassement", "2", "50.00", "100.00"),
            _line(None, "Terrassements", "2", "50.00", "100.00"),
            "m2",
            "m2",
            _dev("0", "0.00"),
            _dev("0.00", "0.00"),
            _dev("0.00", "0.00"),
            ["unité normalisée"],
        ),
        LineComparison(
            "uncertain",
            0.62,
            _line(None, "Peinture", "1", "10.00", "10.00"),
            _line(None, "Enduit", "1", "12.00", "12.00"),
            "m2",
            "m2",
            None,
            None,
            None,
            ["à vérifier"],
        ),
        LineComparison(
            "only_a",
            None,
            _line("9", "Seulement A", "1", "5.00", "5.00"),
            None,
            "m2",
            None,
            None,
            None,
            None,
        ),
        LineComparison(
            "only_b",
            None,
            None,
            _line("8", EVIL, "1", "7.00", "7.00"),
            None,
            "m2",
            None,
            None,
            None,
        ),
    ]
    return BordereauComparison(
        da,
        db,
        "DZD",
        lines,
        D("1115.00"),
        D("1769.00"),
        _dev("654.00", "58.65"),
        2,
        1,
        1,
        1,
        [RATE],
        ["Attention"],
    )


def _open(data: bytes) -> Any:
    return load_workbook(io.BytesIO(data))


def _no_formula(wb: Any) -> None:
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                assert cell.data_type != "f", f"{ws.title}!{cell.coordinate}"


def _all_text(wb: Any) -> list[str]:
    return [
        str(c.value)
        for ws in wb.worksheets
        for row in ws.iter_rows()
        for c in row
        if c.value is not None
    ]


def test_fields_workbook_structure_and_values() -> None:
    cmp, _ = _fields()
    wb = _open(fields_comparison_xlsx(cmp, META))
    assert wb.sheetnames == ["Informations", "Comparaison", "Sources"]
    assert wb.properties.creator == "Contract RAG"
    assert wb.properties.title == "Rapport de test"
    ws = wb["Comparaison"]
    assert ws.freeze_panes == "B2"
    assert ws.auto_filter.ref is not None
    header = [c.value for c in ws[1]]
    assert any("ref.pdf (Référence)" in str(h) for h in header)
    assert ws.max_row == 5
    # Montant : ligne 2, colonnes doc ref (C..G), doc 2 (H..L), doc 3 (M..Q)
    assert ws["C2"].value == "1 000 000,00 DZD"
    assert D(str(ws["D2"].value)) == D("1000000.00")
    assert ws["D2"].number_format == "#,##0.00"
    assert D(str(ws["I2"].value)) == D("1451234.00")
    assert D(str(ws["J2"].value)) == D("451234.00")
    assert D(str(ws["K2"].value)) == D("45.12")
    assert ws["K2"].number_format == '0.00 "%"'
    assert ws["G2"].value in (None, "")
    assert ws["Q2"].value == "à vérifier"
    assert D(str(ws["N2"].value)) == D("950000.00")
    # Durée en jours, pénalité en pourcentage
    assert ws["D3"].number_format == "0"
    assert ws["D4"].number_format == '0.00 "%"'
    assert ws["G3"].value == "à vérifier"
    assert ws["M3"].value is None  # document sans valeur
    assert ws.conditional_formatting


def test_fields_info_sheet_and_sources() -> None:
    cmp, _ = _fields()
    wb = _open(fields_comparison_xlsx(cmp, META))
    texts = _all_text(wb)
    assert "ref.pdf" in texts and "autre.pdf" in texts
    assert "Banque d'Algérie" in texts
    assert "2026-12-02" in texts
    assert "alice" in texts
    assert "Durée approximée : 1 mois = 30 jours" in texts
    assert DISCLAIMER in texts
    assert any(t.startswith("145.1234") for t in texts)
    src = wb["Sources"]
    assert [c.value for c in src[1]][0] == "Champ"
    assert src.freeze_panes == "A2"
    assert src.auto_filter.ref is not None
    assert src.max_row == 1 + 3 + 2 + 2 + 2


def test_fields_injection_is_text() -> None:
    cmp, _ = _fields()
    wb = _open(fields_comparison_xlsx(cmp, META))
    _no_formula(wb)
    ws = wb["Comparaison"]
    evil = ws["H5"]
    assert evil.value == EVIL
    assert evil.data_type == "s"
    sources = [
        c for row in wb["Sources"].iter_rows() for c in row if c.value == "+cmd|' /C calc'!A0"
    ]
    assert sources and sources[0].data_type == "s"


def test_bordereau_workbook_values_and_totals() -> None:
    cmp = _bordereau()
    wb = _open(bordereau_comparison_xlsx(cmp, META))
    assert wb.sheetnames == ["Informations", "Bordereau", "Synthèse"]
    ws = wb["Bordereau"]
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref is not None
    kinds = [ws.cell(row=r, column=1).value for r in range(2, 7)]
    assert kinds == ["même code", "désignation", "à vérifier", "seulement A", "seulement B"]
    assert ws["B3"].value == pytest.approx(0.91)
    assert ws["A2"].value == "même code"
    assert D(str(ws["H2"].value)) == D("1000.00")
    assert D(str(ws["N2"].value)) == D("1650.00")
    assert D(str(ws["S2"].value)) == D("650.00")
    assert D(str(ws["T2"].value)) == D("65.00")
    assert ws["N5"].value is None and ws["H6"].value is None
    assert ws["S4"].value is None
    # ligne de totaux : valeurs fournies, pas de formule
    assert ws["A7"].value == "Totaux"
    assert D(str(ws["H7"].value)) == cmp.total_a
    assert D(str(ws["N7"].value)) == cmp.total_b
    assert D(str(ws["S7"].value)) == D("654.00")
    assert D(str(ws["T7"].value)) == D("58.65")
    syn = wb["Synthèse"]
    values = {
        syn.cell(row=r, column=1).value: syn.cell(row=r, column=2).value
        for r in range(2, syn.max_row + 1)
    }
    assert D(str(values["Total A (A.pdf)"])) == D("1115.00")
    assert D(str(values["Total B (B.pdf)"])) == D("1769.00")
    assert values["Lignes appariées"] == 2
    assert values["Lignes à vérifier"] == 1
    assert values["Lignes seulement dans A"] == 1
    assert values["Lignes seulement dans B"] == 1
    assert values["Devise de comparaison"] == "DZD"


def test_bordereau_injection_and_no_formulas() -> None:
    wb = _open(bordereau_comparison_xlsx(_bordereau(), META))
    _no_formula(wb)
    cell = wb["Bordereau"]["J6"]
    assert cell.value == EVIL
    assert cell.data_type == "s"


def test_bordereau_info_sheet() -> None:
    wb = _open(bordereau_comparison_xlsx(_bordereau(), META))
    texts = _all_text(wb)
    for expected in ("A.pdf", "B.pdf", "Banque d'Algérie", "Attention", DISCLAIMER, "EUR", "DZD"):
        assert expected in texts
    assert all(len(name) <= 31 for name in wb.sheetnames)


def test_empty_comparisons_do_not_crash() -> None:
    da, db = _doc("A"), _doc("B")
    empty = BordereauComparison(
        da, db, None, [], D("0"), D("0"), Deviation(None, None, False, "vide"), 0, 0, 0, 0, [], []
    )
    wb = _open(bordereau_comparison_xlsx(empty, META))
    assert wb["Bordereau"]["A2"].value == "Totaux"
    cmp = FieldComparison(da.document_id, [da, db], [], [], [])
    wb2 = _open(fields_comparison_xlsx(cmp, META))
    assert "Comparaison" in wb2.sheetnames
