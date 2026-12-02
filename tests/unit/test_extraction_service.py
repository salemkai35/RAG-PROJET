import uuid
from decimal import Decimal

import pytest

from contract_rag.extraction.schema import Candidate, FieldName
from contract_rag.extraction.service import choose_best, computed_candidates
from contract_rag.extraction.values import ValueError_, parse_value


def _cand(field: FieldName, num: str, conf: float, prov: str = "explicit") -> Candidate:
    return Candidate(
        field=field,
        value_text=num,
        provenance=prov,  # type: ignore[arg-type]
        confidence=conf,
        chunk_id=uuid.uuid4(),
        quote=num,
        extractor="test",
        value_num=Decimal(num),
        unit="DZD",
    )


def test_choose_best_by_confidence_then_provenance_dedup() -> None:
    a = _cand(FieldName.AMOUNT_HT, "100", 0.75)
    b = _cand(FieldName.AMOUNT_HT, "200", 0.9, "deduced")
    c = _cand(FieldName.AMOUNT_HT, "200.00", 0.9)
    ranked = choose_best([a, b, c], {})
    assert ranked[0] is c  # même confiance : explicite avant déduit
    assert [r.value_text for r in ranked] == ["200.00", "100"]  # doublon de valeur retiré


def test_computed_ttc_and_inconsistency() -> None:
    ht = _cand(FieldName.AMOUNT_HT, "1000000.00", 0.9)
    vat = _cand(FieldName.VAT_RATE, "19", 0.8)
    extra, warnings = computed_candidates({FieldName.AMOUNT_HT: ht, FieldName.VAT_RATE: vat})
    assert extra[0].value_num == Decimal("1190000.00")
    assert extra[0].provenance == "computed" and extra[0].confidence == 0.8
    assert warnings == []
    ttc = _cand(FieldName.AMOUNT_TTC, "1200000.00", 0.9)
    extra, warnings = computed_candidates(
        {FieldName.AMOUNT_HT: ht, FieldName.VAT_RATE: vat, FieldName.AMOUNT_TTC: ttc}
    )
    assert extra == [] and "incohérence" in warnings[0]


def test_parse_value_by_type() -> None:
    assert parse_value(FieldName.AMOUNT_HT, "12 345,50 DA").value_num == Decimal("12345.50")
    assert parse_value(FieldName.RETENTION_RATE, "5").value_num == Decimal("5")
    assert parse_value(FieldName.PENALTY_RATE, "1/1000").value_num == Decimal("0.001")
    d = parse_value(FieldName.DURATION, "12 mois")
    assert (d.value_num, d.unit) == (Decimal("12"), "mois")
    assert str(parse_value(FieldName.SIGNED_DATE, "12/03/2025").value_date) == "2025-03-12"
    assert parse_value(FieldName.CONTRACTOR, "SARL Exemple").value_num is None
    with pytest.raises(ValueError_):
        parse_value(FieldName.AMOUNT_HT, "beaucoup")
