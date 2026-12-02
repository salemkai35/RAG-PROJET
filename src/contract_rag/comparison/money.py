"""Montants : conversion de devises (taux fournis par l'utilisateur), HT/TTC, écarts.

Calculs en ``Decimal`` uniquement ; arrondi au centime (ROUND_HALF_UP) à la toute fin.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from contract_rag.comparison.types import Deviation, ExchangeRate

CENT = Decimal("0.01")
_HUNDRED = Decimal(100)


def quantize_cent(value: Decimal) -> Decimal:
    """Arrondit au centime (ROUND_HALF_UP : 0,005 → 0,01 ; -0,005 → -0,01)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def convert(
    amount: Decimal,
    from_cur: str,
    to_cur: str,
    rates: list[ExchangeRate],
) -> tuple[Decimal | None, ExchangeRate | None]:
    """Convertit ``amount`` de ``from_cur`` vers ``to_cur``.

    - même devise : montant inchangé, aucun taux ;
    - taux direct (1 from = r to) : ``amount × r`` ;
    - taux inverse (1 to = r from) : ``amount / r`` (arrondi au centime à la fin seulement) ;
    - sinon ``(None, None)`` : aucune conversion n'est devinée.
    """
    src, dst = from_cur.strip().upper(), to_cur.strip().upper()
    if src == dst:
        return amount, None
    for rate in rates:
        if (
            rate.from_currency.strip().upper() == src
            and rate.to_currency.strip().upper() == dst
            and rate.rate != 0
        ):
            return quantize_cent(amount * rate.rate), rate
    for rate in rates:
        if (
            rate.from_currency.strip().upper() == dst
            and rate.to_currency.strip().upper() == src
            and rate.rate != 0
        ):
            return quantize_cent(amount / rate.rate), rate
    return None, None


def to_ht(ttc: Decimal, vat_pct: Decimal) -> Decimal:
    """HT = TTC / (1 + TVA/100), au centime."""
    return quantize_cent(ttc / (Decimal(1) + vat_pct / _HUNDRED))


def to_ttc(ht: Decimal, vat_pct: Decimal) -> Decimal:
    """TTC = HT × (1 + TVA/100), au centime."""
    return quantize_cent(ht * (Decimal(1) + vat_pct / _HUNDRED))


def not_comparable(reason: str) -> Deviation:
    """Écart non calculable, avec la raison en français."""
    return Deviation(absolute=None, relative_pct=None, comparable=False, reason=reason)


def deviation(value: Decimal, reference: Decimal, *, round_abs: bool = True) -> Deviation:
    """Écart ``value − reference`` ; relatif en % de ``|reference|`` arrondi à 2 décimales.

    ``round_abs`` arrondit l'écart absolu au centime (montants) ; sinon il reste exact
    (pourcentages, fractions, jours). Le relatif vaut ``None`` si la référence est nulle.
    """
    diff = value - reference
    absolute = quantize_cent(diff) if round_abs else diff
    relative: Decimal | None = None
    if reference != 0:
        relative = (diff / abs(reference) * _HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)
    return Deviation(absolute=absolute, relative_pct=relative, comparable=True)
