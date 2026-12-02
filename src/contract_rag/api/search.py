"""Routes de recherche et de questions-réponses."""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.ai.base import (
    EmbeddingProvider,
    LLMProvider,
    ProviderError,
    ProviderNotConfigured,
    RerankProvider,
)
from contract_rag.ai.registry import build_embeddings, build_llm, build_reranker
from contract_rag.audit.service import record
from contract_rag.auth.deps import get_current_user
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings, get_settings
from contract_rag.core.db import get_session
from contract_rag.qa.answer import answer_question
from contract_rag.search.hybrid import hybrid_search
from contract_rag.search.schemas import QARequest, QAResponse, SearchRequest, SearchResponse

router = APIRouter(prefix="/v1", tags=["recherche"])
logger = logging.getLogger(__name__)
_AUDIT_TEXT_MAX = 500


@dataclass(frozen=True)
class Providers:
    embedder: EmbeddingProvider | None
    reranker: RerankProvider | None
    llm: LLMProvider | None


def get_providers(settings: Settings = Depends(get_settings)) -> Providers:
    """Fournisseurs IA configurés (None si absents). Remplaçable dans les tests."""
    embedder: EmbeddingProvider | None = None
    reranker: RerankProvider | None = None
    llm: LLMProvider | None = None
    with contextlib.suppress(ProviderNotConfigured):
        embedder = build_embeddings(settings)
    with contextlib.suppress(ProviderNotConfigured):
        reranker = build_reranker(settings)
    with contextlib.suppress(ProviderNotConfigured):
        llm = build_llm(settings)
    return Providers(embedder=embedder, reranker=reranker, llm=llm)


@router.post("/search", response_model=SearchResponse)
async def search(
    body: SearchRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    providers: Providers = Depends(get_providers),
    settings: Settings = Depends(get_settings),
) -> SearchResponse:
    try:
        result = await hybrid_search(
            session,
            user,
            body.query,
            filters=body.filters,
            limit=body.limit,
            embedder=providers.embedder,
            reranker=providers.reranker,
            settings=settings,
        )
    except ProviderError as exc:
        logger.warning("fournisseur IA indisponible", extra={"error": str(exc)})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "service IA indisponible") from exc
    record(
        session,
        user=user,
        action="search.query",
        details={"query": body.query[:_AUDIT_TEXT_MAX], "hits": len(result.hits)},
        request=request,
    )
    await session.commit()
    return result


@router.post("/qa", response_model=QAResponse)
async def ask(
    body: QARequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    providers: Providers = Depends(get_providers),
    settings: Settings = Depends(get_settings),
) -> QAResponse:
    if providers.llm is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "aucun LLM configuré")
    try:
        result = await answer_question(
            session,
            user,
            body.question,
            filters=body.filters,
            embedder=providers.embedder,
            reranker=providers.reranker,
            llm=providers.llm,
            settings=settings,
        )
    except ProviderError as exc:
        logger.warning("fournisseur IA indisponible", extra={"error": str(exc)})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "service IA indisponible") from exc
    record(
        session,
        user=user,
        action="qa.ask",
        details={
            "question": body.question[:_AUDIT_TEXT_MAX],
            "found": result.found,
            "documents": sorted({str(c.document_id) for c in result.citations}),
            "model": result.model,
        },
        request=request,
    )
    await session.commit()
    return result
