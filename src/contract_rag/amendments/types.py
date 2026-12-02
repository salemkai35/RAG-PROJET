"""Types du lot 7 : classement des documents, analyse des avenants, état consolidé.

Rappels : calculs en ``Decimal`` (montants au centime, ROUND_HALF_UP) ; durées ramenées en
jours (1 mois = 30 j, 1 an = 365 j, 1 semaine = 7 j ; ``approx=True`` si mois/ans) ; rien
n'est appliqué à l'état consolidé sans validation humaine, sauf demande explicite d'aperçu.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date
from decimal import Decimal
from typing import Literal

from contract_rag.comparison.types import DocumentRef

ChangeType = Literal["modified", "added", "deleted"]
# Thème de la clause modifiée (sert au rapprochement avec l'article du marché de base).
Topic = Literal[
    "amount",  # montant / prix / incidence financière
    "duration",  # délai d'exécution
    "penalty",  # pénalités de retard
    "advance",  # avance
    "retention",  # retenue de garantie
    "bond",  # caution
    "payment",  # modalités de paiement
    "warranty",  # garantie / réception
    "scope",  # objet / consistance des travaux
    "other",
]
ClassifiedKind = Literal[
    "contrat", "avenant", "annexe", "bordereau", "cahier_charges", "proces_verbal", "autre"
]


@dataclass(frozen=True, slots=True)
class Classification:
    kind: ClassifiedKind
    confidence: float  # 0..1
    reasons: list[str] = dc_field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ChangeCandidate:
    """Modification proposée par l'analyse d'un avenant (avant validation humaine)."""

    change_type: ChangeType
    topic: Topic
    target_article_ref: str | None  # n° d'article du marché de base visé, si explicite
    clause_title: str  # titre de l'article de l'avenant
    after_text: str  # texte de la modification (tel qu'écrit dans l'avenant)
    quote: str  # extrait EXACT (sous-chaîne) du passage source
    chunk_id: uuid.UUID | None
    confidence: float
    provenance: Literal["explicit", "deduced"]
    # Incidence financière (hors taxes sauf mention contraire)
    amount_delta: Decimal | None = None  # + augmentation / − diminution
    new_amount: Decimal | None = None  # nouveau montant total (« porté à »)
    amount_basis: Literal["HT", "TTC"] | None = None
    currency: str | None = None
    # Incidence sur le délai, en jours
    duration_delta_days: Decimal | None = None
    new_duration_days: Decimal | None = None
    duration_approx: bool = False


@dataclass(frozen=True, slots=True)
class AmendmentInfo:
    """Résultat de l'analyse d'un avenant."""

    number: str | None  # « 2 » pour « Avenant n° 2 »
    base_reference: str | None  # n° du marché de base tel qu'écrit
    base_reference_quote: str | None
    base_reference_chunk_id: uuid.UUID | None
    signed_date: date | None
    effective_date: date | None  # date d'effet explicite, sinon None
    effective_rule: str | None  # ex. « à compter de sa notification »
    changes: list[ChangeCandidate] = dc_field(default_factory=list)


@dataclass(frozen=True, slots=True)
class BaseFacts:
    """Valeurs initiales du marché de base (issues des champs extraits)."""

    document: DocumentRef
    amount_ht: Decimal | None
    currency: str | None
    duration_days: Decimal | None
    duration_approx: bool
    signed_date: date | None
    articles: list[tuple[str, str, str]] = dc_field(default_factory=list)  # (n°, titre, texte)


@dataclass(frozen=True, slots=True)
class ChangeRecord:
    change_id: uuid.UUID
    change_type: ChangeType
    topic: Topic
    target_article_ref: str | None
    clause_title: str
    after_text: str
    amount_delta: Decimal | None
    new_amount: Decimal | None
    amount_basis: Literal["HT", "TTC"] | None
    currency: str | None
    duration_delta_days: Decimal | None
    new_duration_days: Decimal | None
    duration_approx: bool
    validated: bool
    page_no: int | None
    quote: str


@dataclass(frozen=True, slots=True)
class AmendmentRecord:
    amendment_id: uuid.UUID
    document: DocumentRef
    number: str | None
    signed_date: date | None
    effective_date: date | None
    link_validated: bool
    changes: list[ChangeRecord]


@dataclass(frozen=True, slots=True)
class TimelineEntry:
    effective_date: date
    amendment_id: uuid.UUID
    amendment_number: str | None
    document_title: str
    field: Literal["amount_ht", "duration_days"]
    before: Decimal | None
    after: Decimal | None
    delta: Decimal | None
    change_id: uuid.UUID
    validated: bool
    page_no: int | None
    quote: str
    notes: list[str] = dc_field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ClauseState:
    article_ref: str | None
    title: str
    status: Literal["initial", "modified", "added", "deleted"]
    current_text: str
    modified_by: list[str]  # ex. ["Avenant n° 1 (2025-06-01)"]


@dataclass(frozen=True, slots=True)
class ConsolidatedState:
    base: DocumentRef
    as_of: date
    include_unvalidated: bool
    amount_ht: Decimal | None
    currency: str | None
    duration_days: Decimal | None
    duration_approx: bool
    timeline: list[TimelineEntry]
    applied: list[uuid.UUID]  # avenants pris en compte, dans l'ordre
    ignored: list[tuple[uuid.UUID, str]]  # avenant, raison
    clauses: list[ClauseState]
    warnings: list[str]
