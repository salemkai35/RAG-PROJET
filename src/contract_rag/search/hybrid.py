"""Recherche hybride : plein texte français + similarité vectorielle, fusion RRF, reranking.

Le contrôle d'accès est appliqué DANS les deux requêtes SQL (pas après coup) via
:func:`contract_rag.auth.acl.document_visibility_clause`.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Text, cast, func, literal_column, or_, select, text
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.ai.base import EmbeddingProvider, ProviderError, RerankProvider
from contract_rag.auth.acl import document_visibility_clause
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings
from contract_rag.documents.models import Contract, Document, DocumentStatus
from contract_rag.extraction.queries import fact_clauses
from contract_rag.ingestion.models import ChunkRow
from contract_rag.search.schemas import Hit, SearchFilters, SearchResponse
from contract_rag.search.text import fold

logger = logging.getLogger(__name__)
_FRENCH: ColumnElement[object] = literal_column("'french'::regconfig")


@dataclass
class _Candidate:
    lexical_rank: int | None = None
    vector_rank: int | None = None
    rrf: float = 0.0


def filter_clauses(user: CurrentUser, filters: SearchFilters) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [
        Document.status == DocumentStatus.INDEXED,
        document_visibility_clause(user),
    ]
    if not filters.include_superseded:
        clauses.append(Document.is_current.is_(True))
    if filters.project_ids:
        clauses.append(Document.project_id.in_(filters.project_ids))
    if filters.document_ids:
        clauses.append(Document.id.in_(filters.document_ids))
    if filters.contract_ids:
        clauses.append(Document.contract_id.in_(filters.contract_ids))
    if filters.kinds:
        clauses.append(Document.kind.in_(filters.kinds))
    clauses.extend(fact_clauses(filters.facts))
    return clauses


def or_tsquery(query: str) -> ColumnElement[object]:
    """Requête en OU sur les lexèmes (une question naturelle ne contient pas que des mots
    présents dans le passage) ; le classement ``ts_rank_cd`` favorise les passages couvrant
    le plus de termes."""
    plain = cast(func.plainto_tsquery(_FRENCH, fold(query)), Text)
    return cast(func.replace(plain, "&", "|"), TSQUERY)


async def _lexical(
    session: AsyncSession, query: str, clauses: list[ColumnElement[bool]], limit: int
) -> list[uuid.UUID]:
    tsq = or_tsquery(query)
    stmt = (
        select(ChunkRow.id)
        .join(Document, Document.id == ChunkRow.document_id)
        .where(ChunkRow.tsv.op("@@")(tsq), *clauses)
        .order_by(func.ts_rank_cd(ChunkRow.tsv, tsq).desc(), ChunkRow.id)
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def _vector(
    session: AsyncSession,
    vector: list[float],
    model: str,
    clauses: list[ColumnElement[bool]],
    limit: int,
) -> list[uuid.UUID]:
    # Les filtres (droits, projet…) réduisent les résultats de l'index HNSW : on élargit
    # la liste explorée (pgvector ≥ 0.8 propose aussi hnsw.iterative_scan).
    await session.execute(text(f"SET LOCAL hnsw.ef_search = {max(40, 4 * limit)}"))
    distance = ChunkRow.embedding.cosine_distance(vector)
    stmt = (
        select(ChunkRow.id)
        .join(Document, Document.id == ChunkRow.document_id)
        .where(ChunkRow.embedding.is_not(None), ChunkRow.embedding_model == model, *clauses)
        .order_by(distance, ChunkRow.id)
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


_IDENTIFIER = re.compile(r"[A-Za-z0-9]+(?:[-_/.][A-Za-z0-9]+)+")
_MAX_SCOPED = 20


def identifiers(query: str) -> list[str]:
    """Identifiants plausibles (n° de marché, référence) : ≥ 2 séparateurs ou chiffres+lettres."""
    found = []
    for token in _IDENTIFIER.findall(query):
        if len(token) >= 5 and any(ch.isdigit() for ch in token) and token not in found:
            found.append(token)
    return found


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def referenced_documents(
    session: AsyncSession, query: str, clauses: list[ColumnElement[bool]]
) -> list[uuid.UUID]:
    """Documents accessibles dont le titre, le nom de fichier ou le n° de contrat contient un
    identifiant cité dans la question (ex. « marché IAP-EP-2025-014 » → contrat et avenants)."""
    ids: set[uuid.UUID] = set()
    for token in identifiers(query):
        pattern = f"%{_like_escape(token)}%"
        stmt = (
            select(Document.id)
            .outerjoin(Contract, Contract.id == Document.contract_id)
            .where(
                or_(
                    Document.title.ilike(pattern, escape="\\"),
                    Document.original_filename.ilike(pattern, escape="\\"),
                    Contract.number.ilike(pattern, escape="\\"),
                ),
                *clauses,
            )
            .limit(_MAX_SCOPED + 1)
        )
        ids.update((await session.scalars(stmt)).all())
    # Identifiant trop générique (ex. « 2025 ») : on ne restreint pas.
    return sorted(ids, key=str) if 0 < len(ids) <= _MAX_SCOPED else []


def rrf_fuse(
    lexical: list[uuid.UUID], vector: list[uuid.UUID], k: int
) -> dict[uuid.UUID, _Candidate]:
    fused: dict[uuid.UUID, _Candidate] = {}
    for rank, cid in enumerate(lexical, start=1):
        c = fused.setdefault(cid, _Candidate())
        c.lexical_rank = rank
        c.rrf += 1.0 / (k + rank)
    for rank, cid in enumerate(vector, start=1):
        c = fused.setdefault(cid, _Candidate())
        c.vector_rank = rank
        c.rrf += 1.0 / (k + rank)
    return fused


async def hybrid_search(
    session: AsyncSession,
    user: CurrentUser,
    query: str,
    *,
    filters: SearchFilters,
    limit: int,
    embedder: EmbeddingProvider | None,
    reranker: RerankProvider | None,
    settings: Settings,
) -> SearchResponse:
    clauses = filter_clauses(user, filters)
    scoped = await referenced_documents(session, query, clauses)
    if scoped:
        # La question cite un n° de marché/document : on cherche dans ce(s) document(s).
        clauses.append(Document.id.in_(scoped))
    n = settings.search_candidates
    lexical = await _lexical(session, query, clauses, n)
    vector: list[uuid.UUID] = []
    if embedder is not None:
        result = await embedder.embed([query])
        vector = await _vector(session, result.vectors[0], embedder.model, clauses, n)

    fused = rrf_fuse(lexical, vector, settings.rrf_k)
    ordered = sorted(fused, key=lambda cid: (-fused[cid].rrf, str(cid)))
    pool = ordered[: max(limit, settings.rerank_candidates if reranker else limit)]
    if not pool:
        return SearchResponse(query=query, hits=[], lexical_only=embedder is None)

    rows = {
        r.ChunkRow.id: r
        for r in (
            await session.execute(
                select(ChunkRow, Document.title, Document.original_filename)
                .join(Document, Document.id == ChunkRow.document_id)
                .where(ChunkRow.id.in_(pool))
            )
        ).all()
    }
    pool = [cid for cid in pool if cid in rows]

    rerank_scores: dict[uuid.UUID, float] = {}
    if reranker is not None:
        try:
            items = await reranker.rerank(query, [rows[cid].ChunkRow.content for cid in pool])
            rerank_scores = {pool[it.index]: it.score for it in items if 0 <= it.index < len(pool)}
            pool = sorted(pool, key=lambda cid: -rerank_scores.get(cid, float("-inf")))
        except ProviderError:
            logger.warning("reranker indisponible : ordre RRF conservé")

    hits = []
    for cid in pool[:limit]:
        row = rows[cid]
        chunk: ChunkRow = row.ChunkRow
        cand = fused[cid]
        hits.append(
            Hit(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                document_title=row.title,
                original_filename=row.original_filename,
                ordinal=chunk.ordinal,
                chunk_type=chunk.chunk_type,
                section_path=chunk.section_path,
                article_ref=chunk.article_ref,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                content=chunk.content,
                lexical_rank=cand.lexical_rank,
                vector_rank=cand.vector_rank,
                rrf_score=round(cand.rrf, 6),
                rerank_score=rerank_scores.get(cid),
            )
        )
    return SearchResponse(query=query, hits=hits, lexical_only=embedder is None)
