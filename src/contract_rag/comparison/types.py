"""Types d'entrée et de résultat des comparaisons (contrat entre moteur, API et export Excel).

Règles : tous les calculs en ``Decimal`` ; montants arrondis au centime (ROUND_HALF_UP) ;
écarts relatifs en pourcentage arrondis à 2 décimales ; aucune conversion de devise sans
taux fourni par l'utilisateur ; tout ce qui n'est pas comparable est signalé, jamais deviné.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

Basis = Literal["HT", "TTC"]
MatchKind = Literal["code", "designation", "uncertain", "only_a", "only_b"]


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """1 ``from_currency`` = ``rate`` ``to_currency`` (saisi et daté par l'utilisateur)."""

    from_currency: str
    to_currency: str
    rate: Decimal
    as_of: date
    source: str  # ex. « Banque d'Algérie, cours du 02/12/2026 »


@dataclass(frozen=True, slots=True)
class FactValue:
    """Valeur d'un champ pour un document (issue de ``extracted_fields``)."""

    document_id: uuid.UUID
    field: str
    value_text: str
    value_num: Decimal | None
    value_date: date | None
    unit: str | None  # devise ISO pour un montant ; jours/mois/ans pour une durée
    provenance: str  # explicit | deduced | computed
    confidence: float
    status: str  # pending | validated | corrected (les valeurs rejetées sont exclues)
    page_no: int | None
    article_ref: str | None
    quote: str


@dataclass(frozen=True, slots=True)
class DocumentRef:
    document_id: uuid.UUID
    title: str
    original_filename: str


@dataclass(frozen=True, slots=True)
class Deviation:
    """Écart d'une valeur par rapport à la référence."""

    absolute: Decimal | None  # valeur − référence (unités de la référence)
    relative_pct: Decimal | None  # (valeur − référence) / |référence| × 100 ; None si réf. = 0
    comparable: bool
    reason: str | None = None  # pourquoi non comparable (devise, unité, valeur manquante…)


@dataclass(frozen=True, slots=True)
class FieldCell:
    document_id: uuid.UUID
    value: FactValue | None
    normalized: Decimal | None  # valeur ramenée à l'unité de comparaison (jours, devise réf.)
    normalized_unit: str | None
    deviation: Deviation | None  # None pour la référence elle-même
    uncertain: bool  # confiance faible, déduite/calculée, non validée, ou approximation
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FieldRow:
    field: str
    label: str
    cells: list[FieldCell]


@dataclass(frozen=True, slots=True)
class FieldComparison:
    reference_id: uuid.UUID
    documents: list[DocumentRef]
    rows: list[FieldRow]
    rates_used: list[ExchangeRate]
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class PriceLine:
    """Poste de bordereau (issu de ``price_items``)."""

    item_code: str | None
    designation: str
    unit: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    currency: str | None
    page_no: int | None
    amount_check: str  # ok | mismatch | incomplete


@dataclass(frozen=True, slots=True)
class LineComparison:
    kind: MatchKind
    similarity: float | None  # 0..1 (désignations), None si code identique ou ligne isolée
    a: PriceLine | None
    b: PriceLine | None
    unit_a: str | None  # unités normalisées
    unit_b: str | None
    quantity: Deviation | None
    unit_price: Deviation | None
    amount: Deviation | None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class BordereauComparison:
    document_a: DocumentRef
    document_b: DocumentRef
    currency: str | None  # devise de comparaison (celle de A)
    lines: list[LineComparison]
    total_a: Decimal  # somme des montants de A (lignes avec montant)
    total_b: Decimal  # somme des montants de B, convertie dans la devise de A si taux fourni
    total_deviation: Deviation
    matched: int
    uncertain: int
    only_a: int
    only_b: int
    rates_used: list[ExchangeRate]
    warnings: list[str]
