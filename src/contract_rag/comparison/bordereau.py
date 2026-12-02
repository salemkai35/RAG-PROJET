"""Comparaison de deux bordereaux de prix (appariement, écarts Qté / PU / montant, totaux).

Fonction pure, calculs en ``Decimal``. La devise de comparaison est celle de A (ou de B si
A est inconnue) ; les montants de B sont convertis si un taux est fourni, sinon signalés
comme non comparables.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from contract_rag.comparison.matching import match_lines
from contract_rag.comparison.money import (
    convert,
    deviation,
    not_comparable,
    quantize_cent,
)
from contract_rag.comparison.types import (
    BordereauComparison,
    Deviation,
    DocumentRef,
    ExchangeRate,
    LineComparison,
    PriceLine,
)
from contract_rag.comparison.units import normalize_unit


def _doc_currency(lines: list[PriceLine]) -> str | None:
    counts = Counter(
        line.currency.strip().upper() for line in lines if line.currency and line.currency.strip()
    )
    return counts.most_common(1)[0][0] if counts else None


class _Converter:
    """Ramène des valeurs dans la devise de comparaison et mémorise taux et manques."""

    def __init__(self, target: str | None, rates: list[ExchangeRate]) -> None:
        self.target = target
        self.rates = rates
        self.used: list[ExchangeRate] = []
        self.missing: list[tuple[str, str]] = []

    def to_target(
        self, value: Decimal | None, cur: str | None
    ) -> tuple[Decimal | None, str | None]:
        """Renvoie ``(valeur convertie | None, note | None)`` ; None si taux manquant."""
        if value is None:
            return None, None
        if cur is None or self.target is None or cur == self.target:
            return value, None
        converted, rate = convert(value, cur, self.target, self.rates)
        if converted is None or rate is None:
            pair = (cur, self.target)
            if pair not in self.missing:
                self.missing.append(pair)
            return None, None
        if rate not in self.used:
            self.used.append(rate)
        return converted, f"converti de {cur} en {self.target} (taux {rate.rate})"


def _line_currency(line: PriceLine, doc_cur: str | None) -> str | None:
    own = line.currency.strip().upper() if line.currency else ""
    return own or doc_cur


def _total(lines: list[PriceLine], doc_cur: str | None, conv: _Converter) -> tuple[Decimal, int]:
    """Somme des montants (lignes avec montant) ; nombre de lignes exclues faute de taux."""
    total = Decimal(0)
    excluded = 0
    for line in lines:
        if line.amount is None:
            continue
        value, _ = conv.to_target(line.amount, _line_currency(line, doc_cur))
        if value is None:
            excluded += 1
        else:
            total += value
    return quantize_cent(total), excluded


def _check_note(line: PriceLine | None, label: str) -> str | None:
    if line is not None and line.amount_check == "mismatch":
        return f"Montant incohérent avec Qté × PU dans {label}"
    return None


def _qty_dev(a: Decimal | None, b: Decimal | None, round_abs: bool) -> Deviation:
    if a is None or b is None:
        return not_comparable("valeur manquante")
    return deviation(b, a, round_abs=round_abs)


def _compare_pair(
    a: PriceLine,
    b: PriceLine,
    cur_a: str | None,
    cur_b: str | None,
    conv: _Converter,
) -> tuple[Deviation, Deviation, Deviation, str | None, str | None, list[str]]:
    notes: list[str] = []
    unit_a, unit_b = normalize_unit(a.unit), normalize_unit(b.unit)
    unit_reason: str | None = None
    if unit_a != unit_b:
        unit_reason = (
            f"unités différentes ({unit_a} ≠ {unit_b})"
            if unit_a is not None and unit_b is not None
            else "unité absente d'un des deux postes"
        )
    if unit_reason is not None:
        notes.append(f"Quantité et PU non comparables : {unit_reason}")
        quantity = not_comparable(unit_reason)
        unit_price = not_comparable(unit_reason)
    else:
        quantity = _qty_dev(a.quantity, b.quantity, round_abs=False)
        pu_a, _ = conv.to_target(a.unit_price, cur_a)
        pu_b, pu_note = conv.to_target(b.unit_price, cur_b)
        if a.unit_price is None or b.unit_price is None:
            unit_price = not_comparable("valeur manquante")
        elif pu_a is None or pu_b is None:
            unit_price = not_comparable(_missing_rate_reason(cur_a, cur_b, conv.target))
        else:
            unit_price = deviation(pu_b, pu_a)
            if pu_note:
                notes.append(f"PU de B {pu_note}")
    am_a, _ = conv.to_target(a.amount, cur_a)
    am_b, am_note = conv.to_target(b.amount, cur_b)
    if a.amount is None or b.amount is None:
        amount = not_comparable("montant manquant")
    elif am_a is None or am_b is None:
        amount = not_comparable(_missing_rate_reason(cur_a, cur_b, conv.target))
    else:
        amount = deviation(am_b, am_a)
        if am_note:
            notes.append(f"Montant de B {am_note}")
    return quantity, unit_price, amount, unit_a, unit_b, notes


def _missing_rate_reason(cur_a: str | None, cur_b: str | None, target: str | None) -> str:
    foreign = [c for c in (cur_a, cur_b) if c is not None and c != target]
    return f"devise différente ({', '.join(foreign)} → {target}) sans taux de change fourni"


def compare_bordereaux(
    doc_a: DocumentRef,
    lines_a: list[PriceLine],
    doc_b: DocumentRef,
    lines_b: list[PriceLine],
    *,
    rates: list[ExchangeRate] | None = None,
) -> BordereauComparison:
    """Compare deux bordereaux ; les écarts sont ``B − A`` (relatif à ``|A|``)."""
    rate_list = rates or []
    cur_doc_a, cur_doc_b = _doc_currency(lines_a), _doc_currency(lines_b)
    target = cur_doc_a or cur_doc_b
    conv = _Converter(target, rate_list)
    warnings: list[str] = []
    if cur_doc_a is None and cur_doc_b is not None:
        warnings.append("Devise de A non précisée : supposée identique à celle de B.")
    elif cur_doc_b is None and cur_doc_a is not None:
        warnings.append("Devise de B non précisée : supposée identique à celle de A.")

    out: list[LineComparison] = []
    counts: Counter[str] = Counter()
    mismatches = 0
    for kind, sim, line_a, line_b in match_lines(lines_a, lines_b):
        counts[kind] += 1
        notes: list[str] = []
        for line, label in ((line_a, "A"), (line_b, "B")):
            note = _check_note(line, label)
            if note is not None:
                notes.append(note)
                mismatches += 1
        quantity = unit_price = amount = None
        unit_a = normalize_unit(line_a.unit) if line_a is not None else None
        unit_b = normalize_unit(line_b.unit) if line_b is not None else None
        if line_a is not None and line_b is not None:
            quantity, unit_price, amount, unit_a, unit_b, pair_notes = _compare_pair(
                line_a,
                line_b,
                _line_currency(line_a, cur_doc_a),
                _line_currency(line_b, cur_doc_b),
                conv,
            )
            notes.extend(pair_notes)
            if kind == "uncertain":
                notes.append("Appariement incertain : à vérifier")
        out.append(
            LineComparison(
                kind=kind,
                similarity=sim,
                a=line_a,
                b=line_b,
                unit_a=unit_a,
                unit_b=unit_b,
                quantity=quantity,
                unit_price=unit_price,
                amount=amount,
                notes=notes,
            )
        )

    total_a, excl_a = _total(lines_a, cur_doc_a, conv)
    total_b, excl_b = _total(lines_b, cur_doc_b, conv)
    if excl_a or excl_b:
        total_dev = not_comparable("totaux partiels : montants en devise différente sans taux")
        warnings.append(f"{excl_a + excl_b} montant(s) exclus des totaux faute de taux de change.")
    else:
        total_dev = deviation(total_b, total_a)
    for src, dst in conv.missing:
        warnings.append(f"Devises mixtes sans taux de change ({src} → {dst}).")
    if mismatches:
        warnings.append(f"{mismatches} montant(s) ne correspondent pas à Qté × PU.")

    return BordereauComparison(
        document_a=doc_a,
        document_b=doc_b,
        currency=target,
        lines=out,
        total_a=total_a,
        total_b=total_b,
        total_deviation=total_dev,
        matched=counts["code"] + counts["designation"],
        uncertain=counts["uncertain"],
        only_a=counts["only_a"],
        only_b=counts["only_b"],
        rates_used=conv.used,
        warnings=warnings,
    )
