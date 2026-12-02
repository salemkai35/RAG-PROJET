"""Comparaison des champs contractuels extraits entre plusieurs documents.

Fonction pure : aucune base de données, aucun réseau. Tout calcul est en ``Decimal`` ;
ce qui n'est pas comparable est signalé (jamais deviné).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from contract_rag.comparison.money import (
    convert,
    deviation,
    not_comparable,
    quantize_cent,
    to_ht,
    to_ttc,
)
from contract_rag.comparison.types import (
    Deviation,
    DocumentRef,
    ExchangeRate,
    FactValue,
    FieldCell,
    FieldComparison,
    FieldRow,
)
from contract_rag.comparison.units import duration_to_days, fold_text
from contract_rag.extraction.schema import CATALOG, FieldName, ValueType

_AMOUNT_HT = FieldName.AMOUNT_HT.value
_AMOUNT_TTC = FieldName.AMOUNT_TTC.value
_VAT_RATE = FieldName.VAT_RATE.value


@dataclass(slots=True)
class _Measure:
    """Valeur d'un document ramenée à l'unité de comparaison."""

    fact: FactValue | None
    normalized: Decimal | None = None
    unit: str | None = None
    day_count: int | None = None  # pour les dates : ordinal du jour
    text_key: str | None = None
    reason: str | None = None  # pourquoi aucun écart n'est calculable
    notes: list[str] = field(default_factory=list)
    flagged: bool = False  # approximation, conversion ou recalcul


def _currency(unit: str | None) -> str | None:
    if unit is None:
        return None
    cleaned = unit.strip().upper()
    return cleaned or None


def _resolve_fact(
    facts: dict[str, FactValue], name: str, vat_fallback: bool
) -> tuple[FactValue | None, list[str], bool]:
    """Fait associé au champ ; recalcule HT ↔ TTC depuis la TVA si absent et autorisé."""
    fact = facts.get(name)
    if fact is not None and (fact.value_num is not None or name not in (_AMOUNT_HT, _AMOUNT_TTC)):
        return fact, [], False
    if vat_fallback and name in (_AMOUNT_HT, _AMOUNT_TTC):
        source = facts.get(_AMOUNT_TTC if name == _AMOUNT_HT else _AMOUNT_HT)
        vat = facts.get(_VAT_RATE)
        if (
            source is not None
            and vat is not None
            and source.value_num is not None
            and vat.value_num is not None
        ):
            if name == _AMOUNT_HT:
                value = to_ht(source.value_num, vat.value_num)
                note = "HT recalculé depuis le TTC"
            else:
                value = to_ttc(source.value_num, vat.value_num)
                note = "TTC recalculé depuis le HT"
            derived = FactValue(
                document_id=source.document_id,
                field=name,
                value_text=str(value),
                value_num=value,
                value_date=None,
                unit=source.unit,
                provenance="computed",
                confidence=min(source.confidence, vat.confidence),
                status=source.status,
                page_no=source.page_no,
                article_ref=source.article_ref,
                quote=source.quote,
            )
            return derived, [f"{note} (TVA {vat.value_num} %)"], True
    return fact, [], False


def _measure_amount(
    fact: FactValue,
    *,
    is_ref: bool,
    ref_cur: str | None,
    rates: list[ExchangeRate],
    rates_used: list[ExchangeRate],
    missing_rates: list[tuple[str, str]],
) -> _Measure:
    m = _Measure(fact)
    if fact.value_num is None:
        m.reason = "valeur numérique absente"
        return m
    cur = _currency(fact.unit)
    num = fact.value_num
    m.unit = cur
    if is_ref:
        m.normalized = quantize_cent(num)
        if cur is None:
            m.notes.append("devise non précisée")
        return m
    if cur is None and ref_cur is None:
        m.normalized = quantize_cent(num)
        m.notes.append("devise non précisée")
        m.flagged = True
        return m
    if cur is None or ref_cur is None:
        m.reason = "devise non précisée pour l'un des documents"
        return m
    if cur == ref_cur:
        m.normalized = quantize_cent(num)
        return m
    converted, rate = convert(num, cur, ref_cur, rates)
    if converted is None or rate is None:
        pair = (cur, ref_cur)
        if pair not in missing_rates:
            missing_rates.append(pair)
        m.reason = f"devise différente ({cur} → {ref_cur}) sans taux de change fourni"
        return m
    if rate not in rates_used:
        rates_used.append(rate)
    m.normalized = converted
    m.unit = ref_cur
    m.flagged = True
    m.notes.append(
        f"converti de {cur} en {ref_cur} (taux {rate.rate}, {rate.source}, "
        f"au {rate.as_of.isoformat()})"
    )
    return m


def _measure(
    vtype: ValueType,
    fact: FactValue,
    *,
    is_ref: bool,
    ref_cur: str | None,
    rates: list[ExchangeRate],
    rates_used: list[ExchangeRate],
    missing_rates: list[tuple[str, str]],
) -> _Measure:
    if vtype == "amount":
        return _measure_amount(
            fact,
            is_ref=is_ref,
            ref_cur=ref_cur,
            rates=rates,
            rates_used=rates_used,
            missing_rates=missing_rates,
        )
    m = _Measure(fact)
    if vtype == "text":
        m.text_key = fold_text(fact.value_text)
        m.reason = "champ textuel"
    elif vtype == "date":
        if fact.value_date is None:
            m.reason = "date absente"
        else:
            m.day_count = fact.value_date.toordinal()
            m.unit = "date"
    elif vtype == "duration":
        days, approx = duration_to_days(fact.value_num, fact.unit)
        if days is None:
            m.reason = "durée ou unité de durée absente ou inconnue"
        else:
            m.normalized, m.unit = days, "jours"
            if approx:
                m.flagged = True
                m.notes.append("approximation (1 mois = 30 jours, 1 an = 365 jours)")
    else:  # percent, rate
        if fact.value_num is None:
            m.reason = "valeur numérique absente"
        else:
            m.normalized = fact.value_num
            m.unit = "%" if vtype == "percent" else "fraction"
    return m


def _compute_deviation(vtype: ValueType, m: _Measure, ref: _Measure) -> Deviation:
    """Écart de ``m`` par rapport à ``ref`` (les cas non comparables sont déjà exclus)."""
    if vtype == "date":
        if m.day_count is None or ref.day_count is None:
            return not_comparable("date absente")
        return Deviation(
            absolute=Decimal(m.day_count - ref.day_count), relative_pct=None, comparable=True
        )
    if m.normalized is None or ref.normalized is None:
        return not_comparable("valeur absente")
    return deviation(m.normalized, ref.normalized, round_abs=(vtype == "amount"))


def _cell_deviation(vtype: ValueType, m: _Measure, ref: _Measure, notes: list[str]) -> Deviation:
    if m.fact is None:
        return not_comparable("valeur absente")
    if ref.fact is None:
        return not_comparable("valeur de référence absente")
    if vtype == "text":
        if m.text_key is not None and ref.text_key is not None:
            notes.append("identique" if m.text_key == ref.text_key else "différent")
        return not_comparable("champ textuel")
    if m.reason is not None:
        return not_comparable(m.reason)
    if ref.reason is not None:
        return not_comparable(f"référence non comparable : {ref.reason}")
    return _compute_deviation(vtype, m, ref)


def compare_fields(
    documents: list[DocumentRef],
    facts: dict[uuid.UUID, dict[str, FactValue]],
    fields: list[str],
    *,
    reference_id: uuid.UUID,
    rates: list[ExchangeRate] | None = None,
    vat_fallback: bool = True,
    min_confidence: float = 0.75,
) -> FieldComparison:
    """Compare les champs ``fields`` de plusieurs documents à un document de référence.

    - montants convertis dans la devise de la référence (taux fournis) ;
    - durées ramenées en jours (mois = 30, an = 365 : approximation signalée) ;
    - dates : écart en jours ; pourcentages et taux tels quels ; textes : identique/différent ;
    - HT/TTC recalculés depuis la TVA si absents et ``vat_fallback`` ;
    - ``uncertain`` si confiance < ``min_confidence``, provenance ≠ explicit, statut pending,
      ou approximation / conversion / recalcul.
    """
    if reference_id not in {d.document_id for d in documents}:
        raise ValueError("le document de référence ne figure pas parmi les documents comparés")
    rate_list = rates or []
    rates_used: list[ExchangeRate] = []
    missing_rates: list[tuple[str, str]] = []
    warnings: list[str] = []
    rows: list[FieldRow] = []

    for name in fields:
        try:
            spec = CATALOG[FieldName(name)]
            label, vtype = spec.label, spec.value_type
        except (ValueError, KeyError):
            label, vtype = name, "text"
            warnings.append(f"Champ inconnu « {name} » : traité comme texte.")

        resolved: dict[uuid.UUID, tuple[FactValue | None, list[str], bool]] = {
            d.document_id: _resolve_fact(facts.get(d.document_id, {}), name, vat_fallback)
            for d in documents
        }
        ref_fact = resolved[reference_id][0]
        ref_cur = _currency(ref_fact.unit) if ref_fact is not None else None

        measures: dict[uuid.UUID, _Measure] = {}
        for d in documents:
            fact, extra_notes, recomputed = resolved[d.document_id]
            if fact is None:
                measures[d.document_id] = _Measure(None)
                continue
            m = _measure(
                vtype,
                fact,
                is_ref=d.document_id == reference_id,
                ref_cur=ref_cur,
                rates=rate_list,
                rates_used=rates_used,
                missing_rates=missing_rates,
            )
            m.notes = [*extra_notes, *m.notes]
            m.flagged = m.flagged or recomputed
            measures[d.document_id] = m

        ref_m = measures[reference_id]
        absent: list[str] = []
        cells: list[FieldCell] = []
        for d in documents:
            m = measures[d.document_id]
            is_ref = d.document_id == reference_id
            notes = list(m.notes)
            fact = m.fact
            if fact is None:
                absent.append(d.title)
                notes.append("valeur absente")
            dev: Deviation | None = None if is_ref else _cell_deviation(vtype, m, ref_m, notes)
            flagged = m.flagged
            if not is_ref and dev is not None and dev.comparable and ref_m.flagged:
                flagged = True
                notes.append("la valeur de référence est approximative, recalculée ou convertie")
            uncertain = fact is not None and (
                fact.confidence < min_confidence
                or fact.provenance != "explicit"
                or fact.status == "pending"
                or flagged
            )
            cells.append(
                FieldCell(
                    document_id=d.document_id,
                    value=fact,
                    normalized=m.normalized,
                    normalized_unit=m.unit if m.normalized is not None else None,
                    deviation=dev,
                    uncertain=uncertain,
                    notes=notes,
                )
            )
        rows.append(FieldRow(field=name, label=label, cells=cells))
        if ref_m.fact is None:
            warnings.append(f"Valeur de référence absente pour « {label} » : écarts non calculés.")
        if absent:
            warnings.append(f"Champ « {label} » absent pour : {', '.join(absent)}.")

    for src, dst in missing_rates:
        warnings.append(
            f"Devises mixtes sans taux de change ({src} → {dst}) : montants non comparables."
        )
    return FieldComparison(
        reference_id=reference_id,
        documents=list(documents),
        rows=rows,
        rates_used=rates_used,
        warnings=warnings,
    )
