"""Catalogue des champs contractuels extraits et contrat commun des extracteurs.

Chaque valeur extraite porte :
- sa **provenance** : ``explicit`` (écrite telle quelle), ``deduced`` (interprétée à partir
  du texte, ex. « trois mois » → 3 mois), ``computed`` (calculée en Python à partir d'autres
  valeurs, ex. TTC = HT × (1 + TVA)) ;
- sa **source** (passage, page, article) et une **citation** exacte du texte ;
- une **confiance** (0..1) et un statut de **validation humaine**.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Provenance = Literal["explicit", "deduced", "computed"]
ValueType = Literal["text", "amount", "percent", "duration", "date", "rate"]


class FieldName(enum.StrEnum):
    CONTRACT_NUMBER = "contract_number"  # n° du marché
    OBJECT = "object"  # objet du marché
    CONTRACTOR = "contractor"  # entreprise titulaire
    SIGNED_DATE = "signed_date"  # date de signature
    AMOUNT_HT = "amount_ht"  # montant hors taxes
    VAT_RATE = "vat_rate"  # taux de TVA (%)
    AMOUNT_TTC = "amount_ttc"  # montant toutes taxes comprises
    DURATION = "duration"  # délai d'exécution (valeur + unité : jours/mois)
    PAYMENT_TERMS = "payment_terms"  # modalités / délai de paiement (texte)
    ADVANCE_RATE = "advance_rate"  # avance forfaitaire (%)
    RETENTION_RATE = "retention_rate"  # retenue de garantie (%)
    PERFORMANCE_BOND_RATE = "performance_bond_rate"  # caution de bonne exécution (%)
    PENALTY_RATE = "penalty_rate"  # pénalité de retard (fraction par jour, ex. 1/1000)
    PENALTY_CAP_RATE = "penalty_cap_rate"  # plafond des pénalités (%)
    WARRANTY_PERIOD = "warranty_period"  # délai de garantie (valeur + unité)


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: FieldName
    label: str  # libellé français (affichage, prompts)
    value_type: ValueType


CATALOG: dict[FieldName, FieldSpec] = {
    s.name: s
    for s in (
        FieldSpec(FieldName.CONTRACT_NUMBER, "Numéro du marché", "text"),
        FieldSpec(FieldName.OBJECT, "Objet du marché", "text"),
        FieldSpec(FieldName.CONTRACTOR, "Entreprise titulaire", "text"),
        FieldSpec(FieldName.SIGNED_DATE, "Date de signature", "date"),
        FieldSpec(FieldName.AMOUNT_HT, "Montant HT", "amount"),
        FieldSpec(FieldName.VAT_RATE, "Taux de TVA", "percent"),
        FieldSpec(FieldName.AMOUNT_TTC, "Montant TTC", "amount"),
        FieldSpec(FieldName.DURATION, "Délai d'exécution", "duration"),
        FieldSpec(FieldName.PAYMENT_TERMS, "Modalités de paiement", "text"),
        FieldSpec(FieldName.ADVANCE_RATE, "Avance forfaitaire", "percent"),
        FieldSpec(FieldName.RETENTION_RATE, "Retenue de garantie", "percent"),
        FieldSpec(FieldName.PERFORMANCE_BOND_RATE, "Caution de bonne exécution", "percent"),
        FieldSpec(FieldName.PENALTY_RATE, "Pénalités de retard (par jour)", "rate"),
        FieldSpec(FieldName.PENALTY_CAP_RATE, "Plafond des pénalités", "percent"),
        FieldSpec(FieldName.WARRANTY_PERIOD, "Délai de garantie", "duration"),
    )
}


@dataclass(frozen=True, slots=True)
class ChunkInput:
    """Passage fourni aux extracteurs."""

    chunk_id: uuid.UUID
    content: str
    section_path: str
    article_ref: str | None
    page_start: int | None
    document_title: str


@dataclass(frozen=True, slots=True)
class Candidate:
    """Valeur proposée par un extracteur (règles ou LLM), avant fusion.

    Conventions de valeur :
    - ``amount`` : ``value_num`` en unités monétaires (Decimal), ``unit`` = code devise
      ISO (``DZD``…) si connu ;
    - ``percent`` : ``value_num`` en pourcentage (5 % → ``Decimal("5")``) ;
    - ``rate`` : ``value_num`` = fraction décimale (1/1000 → ``Decimal("0.001")``),
      ``value_text`` = forme écrite (« 1/1000 ») ;
    - ``duration`` : ``value_num`` = nombre, ``unit`` ∈ {"jours", "mois", "ans", "semaines"} ;
    - ``date`` : ``value_date`` ;
    - ``text`` : ``value_text`` seulement.
    ``quote`` est un extrait EXACT (sous-chaîne) du ``content`` du passage source.
    """

    field: FieldName
    value_text: str
    provenance: Provenance
    confidence: float
    chunk_id: uuid.UUID | None
    quote: str
    extractor: str  # ex. "rules-v1", "llm:mistral-small-latest"
    value_num: Decimal | None = None
    value_date: date | None = None
    unit: str | None = None
