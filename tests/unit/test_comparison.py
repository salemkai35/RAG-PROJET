"""Tests du moteur de comparaison (fonctions pures).

Toutes les valeurs attendues sont calculées à la main (voir les commentaires).
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal as D

from contract_rag.comparison.bordereau import compare_bordereaux
from contract_rag.comparison.fields import compare_fields
from contract_rag.comparison.matching import match_lines, normalize_code, similarity
from contract_rag.comparison.money import convert, deviation, to_ht, to_ttc
from contract_rag.comparison.types import (
    DocumentRef,
    ExchangeRate,
    FactValue,
    FieldComparison,
    PriceLine,
)
from contract_rag.comparison.units import duration_to_days, normalize_unit

ID_A, ID_B, ID_C = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
DOC_A = DocumentRef(ID_A, "Marché A", "a.pdf")
DOC_B = DocumentRef(ID_B, "Marché B", "b.pdf")
DOC_C = DocumentRef(ID_C, "Marché C", "c.pdf")
EUR_DZD = ExchangeRate("EUR", "DZD", D("150"), date(2026, 12, 2), "Banque d'Algérie")


# --------------------------------------------------------------------------- écarts


def test_deviation_basic_rounding() -> None:
    # 1 234,56 − 1 000 = 234,56 ; 234,56 / 1 000 × 100 = 23,456 → 23,46
    d = deviation(D("1234.56"), D("1000"))
    assert d.absolute == D("234.56")
    assert d.relative_pct == D("23.46")
    assert d.comparable


def test_deviation_half_up_at_half_cent() -> None:
    # 100,005 − 100 = 0,005 → 0,01 ; relatif 0,005 % → 0,01
    d = deviation(D("100.005"), D("100"))
    assert d.absolute == D("0.01")
    assert d.relative_pct == D("0.01")


def test_deviation_negative() -> None:
    # 900 − 1 200 = −300 ; −300 / 1 200 × 100 = −25
    d = deviation(D("900"), D("1200"))
    assert d.absolute == D("-300.00")
    assert d.relative_pct == D("-25.00")
    # 100 − 300 = −200 ; −200 / 300 × 100 = −66,666… → −66,67
    assert deviation(D("100"), D("300")).relative_pct == D("-66.67")
    # 99,995 − 100 = −0,005 → −0,01 (arrondi loin de zéro) ; relatif −0,005 → −0,01
    d2 = deviation(D("99.995"), D("100"))
    assert d2.absolute == D("-0.01")
    assert d2.relative_pct == D("-0.01")


def test_deviation_reference_zero() -> None:
    d = deviation(D("50"), D("0"))
    assert d.absolute == D("50.00")
    assert d.relative_pct is None
    assert d.comparable


def test_deviation_negative_reference_uses_abs() -> None:
    # −100 → −50 : écart +50 ; relatif 50 / |−100| × 100 = 50
    assert deviation(D("-50"), D("-100")).relative_pct == D("50.00")


# --------------------------------------------------------------------------- devises


def test_convert_same_currency_unchanged() -> None:
    assert convert(D("123.45"), "DZD", "dzd", [EUR_DZD]) == (D("123.45"), None)


def test_convert_direct_rate() -> None:
    # 100 EUR × 150,25 = 15 025,00
    rate = ExchangeRate("EUR", "DZD", D("150.25"), date(2026, 12, 2), "x")
    assert convert(D("100"), "EUR", "DZD", [rate]) == (D("15025.00"), rate)


def test_convert_inverse_rate_rounds_at_end() -> None:
    # 1 000 DZD / 150 = 6,6666… → 6,67
    assert convert(D("1000"), "DZD", "EUR", [EUR_DZD]) == (D("6.67"), EUR_DZD)
    # 100 / 3 = 33,333… → 33,33 (arrondi une seule fois)
    r3 = ExchangeRate("EUR", "DZD", D("3"), date(2026, 12, 2), "x")
    assert convert(D("100"), "DZD", "EUR", [r3])[0] == D("33.33")


def test_convert_without_rate() -> None:
    assert convert(D("10"), "USD", "DZD", [EUR_DZD]) == (None, None)


def test_ht_ttc() -> None:
    # 1 190 / 1,19 = 1 000 ; 1 000 × 1,19 = 1 190
    assert to_ht(D("1190.00"), D("19")) == D("1000.00")
    assert to_ttc(D("1000.00"), D("19")) == D("1190.00")
    # 100,01 × 1,19 = 119,0119 → 119,01 ; 100 / 1,19 = 84,0336… → 84,03
    assert to_ttc(D("100.01"), D("19")) == D("119.01")
    assert to_ht(D("100"), D("19")) == D("84.03")


# --------------------------------------------------------------------------- unités


def test_normalize_unit_variants() -> None:
    for raw in ("m²", "m2", "M2", "m.2", " M² "):
        assert normalize_unit(raw) == "m2"
    assert normalize_unit("m³") == "m3"
    assert normalize_unit("m3") == "m3"
    for raw in ("ml", "m.l.", "mètre linéaire", "ML"):
        assert normalize_unit(raw) == "ml"
    assert normalize_unit("m") == "m"
    assert normalize_unit("mètre") == "m"
    assert normalize_unit("KG") == "kg"
    assert normalize_unit("tonne") == "t"
    for raw in ("u", "U", "unité", "pce", "pièce", "nombre", "nbre"):
        assert normalize_unit(raw) == "u"
    for raw in ("ens", "Ensemble", "ff", "forfait", "F"):
        assert normalize_unit(raw) == "ff"
    assert normalize_unit("litre") == "l"
    assert normalize_unit("heure") == "h"
    assert normalize_unit("jour") == "j"
    assert normalize_unit("Dalle Béton.") == "dalle beton"
    assert normalize_unit(None) is None
    assert normalize_unit("  ") is None


def test_duration_to_days() -> None:
    assert duration_to_days(D("3"), "mois") == (D("90"), True)  # 3 × 30
    assert duration_to_days(D("2"), "semaines") == (D("14"), False)  # 2 × 7
    assert duration_to_days(D("1"), "ans") == (D("365"), True)
    assert duration_to_days(D("10"), "jours") == (D("10"), False)
    assert duration_to_days(D("10"), "lustres") == (None, False)
    assert duration_to_days(None, "jours") == (None, False)
    assert duration_to_days(D("10"), None) == (None, False)


# --------------------------------------------------------------------------- similarité


def test_similarity_identical_and_reformulated() -> None:
    assert similarity("Béton dosé à 350 kg/m3", "béton dosé à 350 kg/m3") == 1.0
    # « fourniture pose carrelage » dans les deux cas après mots vides → Jaccard = 1
    assert (
        similarity("Fourniture et pose de carrelage", "Pose de carrelage, fourniture comprise")
        == 1.0
    )


def test_similarity_numeric_disagreement_penalised() -> None:
    # « beton dose 350 » vs « beton dose 250 » : 13 caractères communs sur 14 chacun,
    # ratio = 2 × 13 / 28 = 13/14 ≈ 0,929 ; × 0,6 ≈ 0,557 < 0,65
    s = similarity("béton dosé à 350", "béton dosé à 250")
    assert s < 0.65
    assert abs(s - (13 / 14) * 0.6) < 1e-9


def test_similarity_unrelated() -> None:
    assert similarity("Terrassement en déblai", "Peinture vinylique") < 0.5
    assert similarity("", "") == 0.0


# --------------------------------------------------------------------------- appariement


def line(
    code: str | None,
    desig: str,
    unit: str | None = "m2",
    qty: str | None = None,
    pu: str | None = None,
    amount: str | None = None,
    currency: str | None = "DZD",
    check: str = "ok",
) -> PriceLine:
    return PriceLine(
        item_code=code,
        designation=desig,
        unit=unit,
        quantity=D(qty) if qty is not None else None,
        unit_price=D(pu) if pu is not None else None,
        amount=D(amount) if amount is not None else None,
        currency=currency,
        page_no=1,
        amount_check=check,
    )


def test_normalize_code() -> None:
    assert normalize_code("01.2") == "1.2"
    assert normalize_code(" 1.2. ") == "1.2"
    assert normalize_code("A-01") == "a-1"
    assert normalize_code("0") == "0"
    assert normalize_code("  ") is None
    assert normalize_code(None) is None


def test_match_by_code_with_leading_zero() -> None:
    a = [line("01.2", "Béton dosé à 350")]
    b = [line("1.2", "Béton dosé à 350 kg/m3")]
    (kind, sim, la, lb), *rest = match_lines(a, b)
    assert (kind, sim, la, lb) == ("code", None, a[0], b[0])
    assert rest == []


def test_same_code_incompatible_designation_not_paired() -> None:
    a = [line("1.1", "Terrassement en déblai")]
    b = [line("1.1", "Peinture vinylique")]
    res = match_lines(a, b)
    assert [r[0] for r in res] == ["only_a", "only_b"]


def test_match_by_designation_and_numeric_disagreement() -> None:
    a = [line(None, "Fourniture et pose de carrelage"), line(None, "Béton dosé à 350")]
    b = [line(None, "Béton dosé à 250"), line(None, "Pose de carrelage, fourniture comprise")]
    res = match_lines(a, b)
    assert res[0][0] == "designation"
    assert res[0][1] == 1.0
    assert res[0][3] is b[1]
    # 350 ≠ 250 : score ≈ 0,557 < 0,65 → non apparié
    assert [r[0] for r in res[1:]] == ["only_a", "only_b"]
    assert res[2][3] is b[0]


def test_uncertain_zone_and_one_to_one() -> None:
    a = [line(None, "Peinture murs"), line(None, "Peinture murs")]
    b = [line(None, "Peinture murs")]
    # sure relevé à 1,01 : un score de 1,0 tombe dans la zone « incertain »
    res = match_lines(a, b, sure=1.01)
    assert res[0][0] == "uncertain"
    assert res[0][1] == 1.0
    assert res[1][0] == "only_a"  # chaque ligne n'est utilisée qu'une fois


def test_output_order_a_then_only_b() -> None:
    a = [line(None, "Grue"), line("2", "Peinture murs")]
    b = [line(None, "Escalier métallique"), line("2", "Peinture murs"), line(None, "Vitrage")]
    res = match_lines(a, b)
    assert [r[0] for r in res] == ["only_a", "code", "only_b", "only_b"]
    assert res[2][3] is b[0]
    assert res[3][3] is b[2]


# --------------------------------------------------------------------------- champs


def fact(
    doc: uuid.UUID,
    name: str,
    *,
    num: str | None = None,
    unit: str | None = None,
    text: str = "",
    day: date | None = None,
    conf: float = 0.9,
    prov: str = "explicit",
    status: str = "validated",
) -> FactValue:
    return FactValue(
        document_id=doc,
        field=name,
        value_text=text or (num or ""),
        value_num=D(num) if num is not None else None,
        value_date=day,
        unit=unit,
        provenance=prov,
        confidence=conf,
        status=status,
        page_no=1,
        article_ref=None,
        quote="q",
    )


def run(
    facts: dict[uuid.UUID, dict[str, FactValue]],
    names: list[str],
    docs: list[DocumentRef] | None = None,
    **kw: object,
) -> FieldComparison:
    return compare_fields(
        docs or [DOC_A, DOC_B],
        facts,
        names,
        reference_id=ID_A,
        **kw,  # type: ignore[arg-type]
    )


def test_amounts_same_currency() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="1000000.00", unit="DZD")},
        ID_B: {"amount_ht": fact(ID_B, "amount_ht", num="1100000.00", unit="DZD")},
    }
    row = run(facts, ["amount_ht"]).rows[0]
    ref, other = row.cells
    assert ref.deviation is None
    assert ref.normalized == D("1000000.00")
    # 1 100 000 − 1 000 000 = 100 000 ; / 1 000 000 × 100 = 10
    assert other.deviation is not None
    assert other.deviation.absolute == D("100000.00")
    assert other.deviation.relative_pct == D("10.00")
    assert not other.uncertain


def test_amount_conversion_with_rate() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="1000000.00", unit="DZD")},
        ID_C: {"amount_ht": fact(ID_C, "amount_ht", num="5000.00", unit="EUR")},
    }
    res = run(facts, ["amount_ht"], [DOC_A, DOC_C], rates=[EUR_DZD])
    cell = res.rows[0].cells[1]
    # 5 000 × 150 = 750 000 ; écart −250 000 ; −250 000 / 1 000 000 × 100 = −25
    assert cell.normalized == D("750000.00")
    assert cell.normalized_unit == "DZD"
    assert cell.deviation is not None
    assert cell.deviation.absolute == D("-250000.00")
    assert cell.deviation.relative_pct == D("-25.00")
    assert cell.uncertain
    assert res.rates_used == [EUR_DZD]


def test_amount_other_currency_without_rate() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="1000000.00", unit="DZD")},
        ID_C: {"amount_ht": fact(ID_C, "amount_ht", num="5000.00", unit="EUR")},
    }
    res = run(facts, ["amount_ht"], [DOC_A, DOC_C])
    dev = res.rows[0].cells[1].deviation
    assert dev is not None and not dev.comparable
    assert dev.reason is not None and "EUR" in dev.reason
    assert res.rates_used == []
    assert any("EUR → DZD" in w for w in res.warnings)


def test_amount_unknown_currencies_assumed_equal() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="200")},
        ID_B: {"amount_ht": fact(ID_B, "amount_ht", num="250")},
    }
    cell = run(facts, ["amount_ht"]).rows[0].cells[1]
    assert cell.deviation is not None and cell.deviation.comparable
    assert cell.deviation.absolute == D("50.00")
    assert cell.deviation.relative_pct == D("25.00")  # 50 / 200 × 100
    assert "devise non précisée" in cell.notes
    assert cell.uncertain


def test_amount_one_currency_unknown_not_comparable() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="200", unit="DZD")},
        ID_B: {"amount_ht": fact(ID_B, "amount_ht", num="250")},
    }
    dev = run(facts, ["amount_ht"]).rows[0].cells[1].deviation
    assert dev is not None and not dev.comparable


def test_vat_fallback_ttc_to_ht() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="1000000.00", unit="DZD")},
        ID_B: {
            "amount_ttc": fact(ID_B, "amount_ttc", num="1190000.00", unit="DZD"),
            "vat_rate": fact(ID_B, "vat_rate", num="19"),
        },
    }
    cell = run(facts, ["amount_ht"]).rows[0].cells[1]
    # 1 190 000 / 1,19 = 1 000 000,00
    assert cell.normalized == D("1000000.00")
    assert cell.deviation is not None and cell.deviation.absolute == D("0.00")
    assert cell.uncertain
    assert any("HT recalculé depuis le TTC" in n for n in cell.notes)
    assert cell.value is not None and cell.value.provenance == "computed"
    # Sans repli : valeur absente
    off = run(facts, ["amount_ht"], vat_fallback=False).rows[0].cells[1]
    assert off.value is None
    assert off.deviation is not None and not off.deviation.comparable


def test_vat_fallback_ht_to_ttc() -> None:
    facts = {
        ID_A: {"amount_ttc": fact(ID_A, "amount_ttc", num="119.00", unit="DZD")},
        ID_B: {
            "amount_ht": fact(ID_B, "amount_ht", num="100.00", unit="DZD"),
            "vat_rate": fact(ID_B, "vat_rate", num="19"),
        },
    }
    cell = run(facts, ["amount_ttc"]).rows[0].cells[1]
    assert cell.normalized == D("119.00")  # 100 × 1,19
    assert any("TTC recalculé depuis le HT" in n for n in cell.notes)


def test_duration_months_vs_days() -> None:
    facts = {
        ID_A: {"duration": fact(ID_A, "duration", num="3", unit="mois")},
        ID_B: {"duration": fact(ID_B, "duration", num="100", unit="jours")},
    }
    ref, other = run(facts, ["duration"]).rows[0].cells
    assert ref.normalized == D("90")  # 3 × 30
    assert ref.uncertain  # approximation
    assert other.deviation is not None
    assert other.deviation.absolute == D("10")  # 100 − 90
    assert other.deviation.relative_pct == D("11.11")  # 10 / 90 × 100 = 11,111…
    assert other.uncertain  # la référence est approximative


def test_dates_deviation_in_days() -> None:
    facts = {
        ID_A: {"signed_date": fact(ID_A, "signed_date", day=date(2026, 1, 1))},
        ID_B: {"signed_date": fact(ID_B, "signed_date", day=date(2026, 3, 2))},
    }
    dev = run(facts, ["signed_date"]).rows[0].cells[1].deviation
    # 1er janv. → 2 mars 2026 : 31 + 28 + 1 = 60 jours
    assert dev is not None and dev.comparable
    assert dev.absolute == D("60")
    assert dev.relative_pct is None


def test_percent_and_rate_exact() -> None:
    facts = {
        ID_A: {
            "advance_rate": fact(ID_A, "advance_rate", num="10"),
            "penalty_rate": fact(ID_A, "penalty_rate", num="0.001"),
        },
        ID_B: {
            "advance_rate": fact(ID_B, "advance_rate", num="15"),
            "penalty_rate": fact(ID_B, "penalty_rate", num="0.0005"),
        },
    }
    res = run(facts, ["advance_rate", "penalty_rate"])
    adv = res.rows[0].cells[1].deviation
    pen = res.rows[1].cells[1].deviation
    assert adv is not None and adv.absolute == D("5") and adv.relative_pct == D("50.00")
    # 0,0005 − 0,001 = −0,0005 (non arrondi au centime) ; −0,0005 / 0,001 × 100 = −50
    assert pen is not None and pen.absolute == D("-0.0005") and pen.relative_pct == D("-50.00")


def test_text_fields_identical_or_different() -> None:
    facts = {
        ID_A: {
            "contractor": fact(ID_A, "contractor", text="Société ABC"),
            "object": fact(ID_A, "object", text="Construction d'une école"),
        },
        ID_B: {
            "contractor": fact(ID_B, "contractor", text="SOCIETE  abc"),
            "object": fact(ID_B, "object", text="Réhabilitation d'un lycée"),
        },
    }
    res = run(facts, ["contractor", "object"])
    c1, c2 = res.rows[0].cells[1], res.rows[1].cells[1]
    assert c1.deviation is not None and not c1.deviation.comparable
    assert c1.deviation.reason == "champ textuel"
    assert "identique" in c1.notes
    assert "différent" in c2.notes


def test_missing_values_and_warnings() -> None:
    facts = {
        ID_A: {"amount_ht": fact(ID_A, "amount_ht", num="100", unit="DZD")},
        ID_B: {},
    }
    res = run(facts, ["amount_ht"])
    cell = res.rows[0].cells[1]
    assert cell.value is None and not cell.uncertain
    assert cell.deviation is not None and not cell.deviation.comparable
    assert any("absent" in w for w in res.warnings)
    # référence absente
    facts2 = {ID_A: {}, ID_B: {"amount_ht": fact(ID_B, "amount_ht", num="1", unit="DZD")}}
    res2 = run(facts2, ["amount_ht"])
    dev = res2.rows[0].cells[1].deviation
    assert dev is not None and not dev.comparable
    assert res2.rows[0].cells[0].deviation is None


def test_uncertainty_rules() -> None:
    facts = {
        ID_A: {"advance_rate": fact(ID_A, "advance_rate", num="10")},
        ID_B: {"advance_rate": fact(ID_B, "advance_rate", num="10", conf=0.5)},
        ID_C: {"advance_rate": fact(ID_C, "advance_rate", num="10", status="pending")},
    }
    cells = run(facts, ["advance_rate"], [DOC_A, DOC_B, DOC_C]).rows[0].cells
    assert [c.uncertain for c in cells] == [False, True, True]
    facts[ID_B]["advance_rate"] = fact(ID_B, "advance_rate", num="10", prov="deduced")
    assert run(facts, ["advance_rate"]).rows[0].cells[1].uncertain
    # seuil réglable : 0,5 < 0,6 mais ≥ 0,4
    facts[ID_B]["advance_rate"] = fact(ID_B, "advance_rate", num="10", conf=0.5)
    assert not run(facts, ["advance_rate"], min_confidence=0.4).rows[0].cells[1].uncertain


# --------------------------------------------------------------------------- bordereaux


def sample_lines() -> tuple[list[PriceLine], list[PriceLine]]:
    a = [
        line("01.2", "Béton dosé à 350 kg/m3", "m³", "10", "100", "1000"),
        line(None, "Fourniture et pose de carrelage", "m²", "50", "2000", "100000"),
        line("3.1", "Peinture murs", "m2", "20", "500", "10000"),
        line(None, "Grue", "ff", None, None, "5000"),
    ]
    b = [
        line("1.2", "Béton dosé à 350 kg/m3", "m3", "12", "110", "1320"),
        line(None, "Fourniture et pose du carrelage", "m2", "40", "2100", "84000"),
        line("3.1", "Peinture murs", "m3", "20", "500", "10000", check="mismatch"),
        line(None, "Escalier métallique", "u", "1", "2000", "2000"),
    ]
    return a, b


def test_bordereau_full_comparison() -> None:
    a, b = sample_lines()
    res = compare_bordereaux(DOC_A, a, DOC_B, b)
    assert [x.kind for x in res.lines] == ["code", "designation", "code", "only_a", "only_b"]
    assert res.currency == "DZD"

    l1 = res.lines[0]
    assert (l1.unit_a, l1.unit_b) == ("m3", "m3")
    assert l1.quantity is not None and l1.quantity.absolute == D("2")  # 12 − 10
    assert l1.quantity.relative_pct == D("20.00")  # 2 / 10
    assert l1.unit_price is not None and l1.unit_price.absolute == D("10.00")  # 110 − 100
    assert l1.unit_price.relative_pct == D("10.00")
    assert l1.amount is not None and l1.amount.absolute == D("320.00")  # 1320 − 1000
    assert l1.amount.relative_pct == D("32.00")

    l2 = res.lines[1]
    assert l2.similarity == 1.0
    assert l2.quantity is not None and l2.quantity.absolute == D("-10")  # 40 − 50
    assert l2.quantity.relative_pct == D("-20.00")
    assert l2.unit_price is not None and l2.unit_price.absolute == D("100.00")  # 2100 − 2000
    assert l2.unit_price.relative_pct == D("5.00")
    assert l2.amount is not None and l2.amount.absolute == D("-16000.00")  # 84000 − 100000
    assert l2.amount.relative_pct == D("-16.00")


def test_bordereau_unit_mismatch_and_amount_check_note() -> None:
    a, b = sample_lines()
    l3 = compare_bordereaux(DOC_A, a, DOC_B, b).lines[2]
    assert (l3.unit_a, l3.unit_b) == ("m2", "m3")
    assert l3.quantity is not None and not l3.quantity.comparable
    assert l3.unit_price is not None and not l3.unit_price.comparable
    assert l3.amount is not None and l3.amount.comparable  # le montant reste comparable
    assert l3.amount.absolute == D("0.00")
    assert any("incohérent" in n and "B" in n for n in l3.notes)


def test_bordereau_totals_and_counters() -> None:
    a, b = sample_lines()
    res = compare_bordereaux(DOC_A, a, DOC_B, b)
    # A : 1 000 + 100 000 + 10 000 + 5 000 = 116 000 ; B : 1 320 + 84 000 + 10 000 + 2 000 = 97 320
    assert res.total_a == D("116000.00")
    assert res.total_b == D("97320.00")
    # 97 320 − 116 000 = −18 680 ; −18 680 / 116 000 × 100 = −16,1034… → −16,10
    assert res.total_deviation.absolute == D("-18680.00")
    assert res.total_deviation.relative_pct == D("-16.10")
    assert (res.matched, res.uncertain, res.only_a, res.only_b) == (3, 0, 1, 1)
    only_a, only_b = res.lines[3], res.lines[4]
    assert only_a.b is None and only_a.amount is None
    assert only_b.a is None and only_b.unit_b == "u"
    assert any("Qté × PU" in w for w in res.warnings)


def test_bordereau_currency_conversion_with_rate() -> None:
    a = [line("1", "Peinture murs", "m2", "10", "100", "1000", "DZD")]
    b = [line("1", "Peinture murs", "m2", "10", "0.5", "5", "EUR")]
    rate = ExchangeRate("EUR", "DZD", D("200"), date(2026, 12, 2), "test")
    res = compare_bordereaux(DOC_A, a, DOC_B, b, rates=[rate])
    ln = res.lines[0]
    # PU : 0,5 × 200 = 100,00 ; montant : 5 × 200 = 1 000,00 → écarts nuls
    assert ln.unit_price is not None and ln.unit_price.absolute == D("0.00")
    assert ln.amount is not None and ln.amount.absolute == D("0.00")
    assert res.total_b == D("1000.00")
    assert res.total_deviation.absolute == D("0.00")
    assert res.rates_used == [rate]


def test_bordereau_currency_without_rate() -> None:
    a = [line("1", "Peinture murs", "m2", "10", "100", "1000", "DZD")]
    b = [line("1", "Peinture murs", "m2", "10", "0.5", "5", "EUR")]
    res = compare_bordereaux(DOC_A, a, DOC_B, b)
    ln = res.lines[0]
    assert ln.amount is not None and not ln.amount.comparable
    assert ln.unit_price is not None and not ln.unit_price.comparable
    assert (
        ln.quantity is not None and ln.quantity.comparable
    )  # la quantité ne dépend pas de la devise
    assert res.total_b == D("0.00")
    assert not res.total_deviation.comparable
    assert res.rates_used == []
    assert any("EUR → DZD" in w for w in res.warnings)


def test_bordereau_currency_from_b_when_a_unknown() -> None:
    a = [line("1", "Peinture murs", "m2", "10", "100", "1000", None)]
    b = [line("1", "Peinture murs", "m2", "10", "100", "1200", "EUR")]
    res = compare_bordereaux(DOC_A, a, DOC_B, b)
    assert res.currency == "EUR"
    assert res.lines[0].amount is not None
    assert res.lines[0].amount.absolute == D("200.00")  # 1 200 − 1 000
    assert res.lines[0].amount.relative_pct == D("20.00")
