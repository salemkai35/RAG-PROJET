"""Bordereaux de prix : détection de l'en-tête, nombres au format français, contrôle Qté × PU.

Tous les calculs sont faits en ``Decimal`` (jamais par le LLM, jamais en flottant).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

AmountCheck = Literal["ok", "mismatch", "incomplete"]
Field = Literal["code", "designation", "unit", "quantity", "unit_price", "amount"]

_CENT = Decimal("0.01")
_TOLERANCE = Decimal("0.01")  # écart toléré (arrondi au centime)
_SPACES = re.compile(r"[\s   ']+")
_CURRENCY = re.compile(r"(?i)\b(dzd|da|eur|euros?|usd)\b|[€$]")
_NUMBER = re.compile(r"^[-+]?\(?\d[\d.,]*\)?$")

# Libellés d'en-tête (repliés : minuscules, sans accents ni ponctuation), du plus spécifique
# au plus général. L'ordre compte : « prix unitaire » avant « prix ».
_HEADERS: list[tuple[Field, tuple[str, ...]]] = [
    ("unit_price", ("prix unitaire", "p u", "pu", "prix u", "prix unit")),
    ("amount", ("montant", "prix total", "total")),
    ("quantity", ("quantite", "qte", "quant", "qtite")),
    ("unit", ("unite", "u")),
    ("designation", ("designation", "libelle", "description", "nature", "ouvrage", "travaux")),
    ("code", ("n", "no", "num", "numero", "code", "art", "article", "item", "poste", "ref")),
]
_TOTAL_ROW = re.compile(r"^(sous[- ]?)?total|^montant total|^tva|^t\.?t\.?c|^net a payer")


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    no_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", no_accents.lower()).strip()


def parse_french_number(text: str) -> Decimal | None:
    """« 12 345 678,90 DA » → 12345678.90 ; « 1.234,5 » → 1234.5 ; « (150,00) » → -150.00.

    Renvoie None si la cellule n'est pas un nombre (texte, vide, « néant »…).
    """
    raw = _CURRENCY.sub("", text or "")
    raw = _SPACES.sub("", raw).strip()
    if not raw or not _NUMBER.match(raw):
        return None
    negative = raw.startswith("-") or (raw.startswith("(") and raw.endswith(")"))
    raw = raw.strip("+-()")
    if "," in raw and "." in raw:
        # Le dernier séparateur est le séparateur décimal.
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        # Plusieurs virgules = séparateurs de milliers ; une seule = séparateur décimal.
        raw = raw.replace(",", "") if raw.count(",") > 1 else raw.replace(",", ".")
    elif raw.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
        raw = raw.replace(".", "")  # points = séparateurs de milliers
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return -value if negative else value


def detect_currency(*texts: str) -> str | None:
    for text in texts:
        found = _CURRENCY.search(text or "")
        if found:
            token = found.group(0).lower()
            if token in ("da", "dzd"):
                return "DZD"
            if token in ("€", "eur", "euro", "euros"):
                return "EUR"
            if token in ("$", "usd"):
                return "USD"
    return None


def map_header(cells: list[str]) -> dict[Field, int] | None:
    """Associe les colonnes aux champs ; None si ce n'est pas un en-tête de bordereau."""
    mapping: dict[Field, int] = {}
    for idx, cell in enumerate(cells):
        folded = _fold(cell)
        if not folded:
            continue
        for fld, labels in _HEADERS:
            if fld in mapping:
                continue
            if any(folded == lab or folded.startswith(lab + " ") for lab in labels):
                mapping[fld] = idx
                break
    if "designation" in mapping and ("unit_price" in mapping or "amount" in mapping):
        return mapping
    return None


@dataclass(frozen=True, slots=True)
class PriceItem:
    ordinal: int
    item_code: str | None
    designation: str
    unit: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    currency: str | None
    amount_check: AmountCheck
    raw: list[str] = field(default_factory=list)


def check_amount(
    quantity: Decimal | None, unit_price: Decimal | None, amount: Decimal | None
) -> AmountCheck:
    if quantity is None or unit_price is None or amount is None:
        return "incomplete"
    expected = (quantity * unit_price).quantize(_CENT, ROUND_HALF_UP)
    return "ok" if abs(expected - amount) <= _TOLERANCE else "mismatch"


def _cell(row: list[str], mapping: dict[Field, int], fld: Field) -> str:
    idx = mapping.get(fld)
    return row[idx].strip() if idx is not None and idx < len(row) else ""


def extract_price_items(rows: list[list[str]], *, start_ordinal: int = 0) -> list[PriceItem]:
    """Lignes d'un tableau → postes du bordereau (vide si le tableau n'en est pas un).

    L'en-tête est cherché dans les 3 premières lignes ; les lignes de total, de TVA et les
    répétitions d'en-tête sont ignorées.
    """
    header_idx, mapping = None, None
    for i, row in enumerate(rows[:3]):
        mapping = map_header(row)
        if mapping:
            header_idx = i
            break
    if mapping is None or header_idx is None:
        return []
    currency_header = detect_currency(*rows[header_idx])
    items: list[PriceItem] = []
    for row in rows[header_idx + 1 :]:
        if map_header(row):
            continue  # en-tête répété (tableau sur plusieurs pages)
        designation = _cell(row, mapping, "designation")
        if not designation or _TOTAL_ROW.match(_fold(designation)):
            continue
        qty_txt = _cell(row, mapping, "quantity")
        pu_txt = _cell(row, mapping, "unit_price")
        amt_txt = _cell(row, mapping, "amount")
        quantity = parse_french_number(qty_txt)
        unit_price = parse_french_number(pu_txt)
        amount = parse_french_number(amt_txt)
        if quantity is None and unit_price is None and amount is None:
            continue  # ligne de titre de lot / commentaire
        items.append(
            PriceItem(
                ordinal=start_ordinal + len(items),
                item_code=_cell(row, mapping, "code") or None,
                designation=designation,
                unit=_cell(row, mapping, "unit") or None,
                quantity=quantity,
                unit_price=unit_price.quantize(_CENT, ROUND_HALF_UP) if unit_price else unit_price,
                amount=amount.quantize(_CENT, ROUND_HALF_UP) if amount else amount,
                currency=detect_currency(pu_txt, amt_txt) or currency_header,
                amount_check=check_amount(quantity, unit_price, amount),
                raw=[c.strip() for c in row],
            )
        )
    return items
