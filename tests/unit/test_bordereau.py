from decimal import Decimal

import pytest

from contract_rag.ingestion.pipeline import ocr_text_to_blocks
from contract_rag.parsing.bordereau import (
    check_amount,
    detect_currency,
    extract_price_items,
    map_header,
    parse_french_number,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 345 678,90 DA", Decimal("12345678.90")),
        ("12 345,5", Decimal("12345.5")),
        ("1.234.567,89", Decimal("1234567.89")),
        ("1,234,567.89", Decimal("1234567.89")),
        ("1234.5", Decimal("1234.5")),
        ("1.500", Decimal("1500")),
        ("(150,00)", Decimal("-150.00")),
        ("-3", Decimal("-3")),
        ("45 €", Decimal("45")),
        ("", None),
        ("néant", None),
        ("m²", None),
        ("12 ml", None),
    ],
)
def test_parse_french_number(text: str, expected: Decimal | None) -> None:
    assert parse_french_number(text) == expected


def test_detect_currency() -> None:
    assert detect_currency("Montant HT (DA)") == "DZD"
    assert detect_currency("PU en €") == "EUR"
    assert detect_currency("Montant") is None


def test_map_header_variants() -> None:
    mapping = map_header(["N°", "Désignation des ouvrages", "U", "Qté", "P.U. HT", "Montant HT"])
    assert mapping == {
        "code": 0,
        "designation": 1,
        "unit": 2,
        "quantity": 3,
        "unit_price": 4,
        "amount": 5,
    }
    assert map_header(["Article", "Objet", "Délai"]) is None


def test_check_amount() -> None:
    assert check_amount(Decimal("12.5"), Decimal("1000.00"), Decimal("12500.00")) == "ok"
    assert check_amount(Decimal("3"), Decimal("33.33"), Decimal("99.99")) == "ok"
    assert check_amount(Decimal("3"), Decimal("10"), Decimal("31")) == "mismatch"
    assert check_amount(None, Decimal("10"), Decimal("31")) == "incomplete"


def test_extract_price_items_skips_totals_and_titles() -> None:
    rows = [
        ["Bordereau des prix", "", "", "", "", ""],
        ["N°", "Désignation", "Unité", "Quantité", "PU HT (DA)", "Montant HT (DA)"],
        ["", "LOT 1 - TERRASSEMENTS", "", "", "", ""],
        ["1.1", "Déblais en terrain meuble", "m³", "1 250,00", "850,00", "1 062 500,00"],
        ["1.2", "Remblais compactés", "m³", "400", "1 200,00", "500 000,00"],
        ["N°", "Désignation", "Unité", "Quantité", "PU HT (DA)", "Montant HT (DA)"],
        ["", "Total HT", "", "", "", "1 562 500,00"],
        ["", "TVA 19 %", "", "", "", "296 875,00"],
    ]
    items = extract_price_items(rows)
    assert [i.item_code for i in items] == ["1.1", "1.2"]
    assert items[0].quantity == Decimal("1250.00") and items[0].amount == Decimal("1062500.00")
    assert items[0].currency == "DZD"
    assert items[0].amount_check == "ok"
    assert items[1].amount_check == "mismatch"  # 400 × 1 200 = 480 000 ≠ 500 000
    assert items[1].ordinal == 1


def test_non_bordereau_table_ignored() -> None:
    assert extract_price_items([["Phase", "Durée"], ["Études", "30 jours"]]) == []


def test_ocr_text_to_blocks_detects_headings() -> None:
    text = "ARTICLE 7 – Pénalités de retard\n\nUne pénalité de 1/1000 par jour.\nPlafond 10 %."
    blocks = ocr_text_to_blocks(text, 4)
    assert [b.kind for b in blocks] == ["heading", "paragraph"]
    assert all(b.page_no == 4 for b in blocks)
