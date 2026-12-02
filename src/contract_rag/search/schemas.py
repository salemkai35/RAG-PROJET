"""Contrats d'entrée/sortie de la recherche et des questions-réponses (API v1).

Ces schémas sont aussi le contrat des clients Open WebUI (Pipe/Tool) et de l'évaluation.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from contract_rag.documents.models import DocumentKind


class FactFilters(BaseModel):
    """Filtres structurés sur les valeurs extraites retenues (non rejetées) — lot 5.

    Les durées sont comparées en jours (1 mois = 30 jours, 1 an = 365 jours : approximation).
    """

    contractor: str | None = Field(default=None, max_length=200)  # sous-chaîne, sans casse
    contract_number: str | None = Field(default=None, max_length=100)
    amount_ht_min: Decimal | None = None
    amount_ht_max: Decimal | None = None
    signed_from: date | None = None
    signed_to: date | None = None
    duration_days_max: int | None = Field(default=None, ge=0)
    duration_days_min: int | None = Field(default=None, ge=0)
    validated_only: bool = False  # uniquement des valeurs validées/corrigées par un humain


class SearchFilters(BaseModel):
    project_ids: list[uuid.UUID] | None = None
    document_ids: list[uuid.UUID] | None = None
    contract_ids: list[uuid.UUID] | None = None
    kinds: list[DocumentKind] | None = None
    include_superseded: bool = False  # versions antérieures exclues par défaut
    facts: FactFilters | None = None


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    limit: int = Field(default=10, ge=1, le=50)


class Hit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    original_filename: str
    ordinal: int
    chunk_type: str
    section_path: str
    article_ref: str | None
    page_start: int | None
    page_end: int | None
    content: str
    lexical_rank: int | None  # rang 1.. dans la liste plein texte (None si absent)
    vector_rank: int | None  # rang 1.. dans la liste vectorielle (None si absent)
    rrf_score: float
    rerank_score: float | None


class SearchResponse(BaseModel):
    query: str
    hits: list[Hit]
    lexical_only: bool  # True si aucun fournisseur d'embeddings n'est configuré


class QARequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    filters: SearchFilters = Field(default_factory=SearchFilters)


class Citation(BaseModel):
    n: int  # numéro utilisé dans la réponse : [1], [2]…
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    original_filename: str
    page_start: int | None
    page_end: int | None
    article_ref: str | None
    section_path: str


class QAResponse(BaseModel):
    question: str
    found: bool  # False : information absente des documents accessibles
    answer: str  # Markdown, citations sous la forme [n]
    citations: list[Citation]
    model: str | None
    retrieved: int  # nombre de passages fournis au LLM
