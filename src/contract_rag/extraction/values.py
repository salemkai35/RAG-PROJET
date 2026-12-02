"""Conversion d'une valeur saisie par un humain (correction) selon le type du champ."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from contract_rag.extraction.llm import parse_duration, parse_fr_date, parse_percent, parse_rate
from contract_rag.extraction.schema import CATALOG, FieldName
from contract_rag.parsing.bordereau import detect_currency, parse_french_number


class ValueError_(Exception):  # noqa: N801 - évite de masquer le ValueError natif
    """Valeur saisie impossible à interpréter pour le type du champ."""


@dataclass(frozen=True, slots=True)
class ParsedValue:
    value_num: Decimal | None = None
    value_date: date | None = None
    unit: str | None = None


def parse_value(field: FieldName, text: str) -> ParsedValue:
    kind = CATALOG[field].value_type
    raw = text.strip()
    if not raw:
        raise ValueError_("valeur vide")
    if kind == "text":
        return ParsedValue()
    if kind == "amount":
        num = parse_french_number(raw)
        if num is None:
            raise ValueError_("montant illisible (ex. « 12 345 678,90 DA »)")
        return ParsedValue(value_num=num, unit=detect_currency(raw))
    if kind == "percent":
        pct = parse_percent(raw if "%" in raw or "pour" in raw.lower() else f"{raw} %")
        if pct is None:
            raise ValueError_("pourcentage illisible (ex. « 5 % »)")
        return ParsedValue(value_num=pct)
    if kind == "rate":
        rate = parse_rate(raw)
        if rate is None:
            raise ValueError_("taux illisible (ex. « 1/1000 »)")
        return ParsedValue(value_num=rate)
    if kind == "duration":
        parsed = parse_duration(raw)
        if parsed is None:
            raise ValueError_("durée illisible (ex. « 12 mois », « 90 jours »)")
        return ParsedValue(value_num=parsed[0], unit=parsed[1])
    day = parse_fr_date(raw)
    if day is None:
        raise ValueError_("date illisible (ex. « 12/03/2025 » ou « 12 mars 2025 »)")
    return ParsedValue(value_date=day)
