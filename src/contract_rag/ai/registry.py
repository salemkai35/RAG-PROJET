"""Construction des fournisseurs d'IA à partir de la configuration."""

from __future__ import annotations

import httpx

from contract_rag.ai.base import (
    EmbeddingProvider,
    LLMProvider,
    OCRProvider,
    ProviderNotConfigured,
    RerankProvider,
)
from contract_rag.ai.guards import check_url_allowed
from contract_rag.ai.http import SleepFn
from contract_rag.ai.openai_compat import (
    OpenAICompatEmbeddings,
    OpenAICompatLLM,
    OpenAICompatVLMOCR,
)
from contract_rag.ai.tei import TEIEmbeddings, TEIReranker
from contract_rag.ai.tesseract_http import TesseractHTTPOCR
from contract_rag.core.config import Settings

_shared_client: httpx.AsyncClient | None = None


def get_shared_client(settings: Settings) -> httpx.AsyncClient:
    """Client HTTP partagé (créé à la première utilisation)."""
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = httpx.AsyncClient(timeout=settings.ai_timeout_seconds)
    return _shared_client


async def close_shared_client() -> None:
    """Ferme le client partagé (à appeler à l'arrêt de l'application)."""
    global _shared_client
    if _shared_client is not None:
        await _shared_client.aclose()
        _shared_client = None


def _require(url: str | None, model: str | None, label: str, *, need_model: bool = True) -> str:
    if not url:
        raise ProviderNotConfigured(f"{label} : URL de base manquante")
    if need_model and not model:
        raise ProviderNotConfigured(f"{label} : modèle manquant")
    return url


def _key(secret: object) -> str | None:
    getter = getattr(secret, "get_secret_value", None)
    return str(getter()) if getter is not None else None


def build_llm(
    settings: Settings, *, client: httpx.AsyncClient | None = None, sleep: SleepFn | None = None
) -> LLMProvider:
    if settings.llm_provider == "none":
        raise ProviderNotConfigured("Aucun LLM configuré")
    url = _require(settings.llm_base_url, settings.llm_model, "LLM")
    check_url_allowed(url, settings)
    assert settings.llm_model is not None  # noqa: S101 - garanti par _require
    return OpenAICompatLLM(
        client or get_shared_client(settings),
        url,
        settings.llm_model,
        api_key=_key(settings.llm_api_key),
        max_retries=settings.ai_max_retries,
        sleep=sleep,
    )


def build_embeddings(
    settings: Settings, *, client: httpx.AsyncClient | None = None, sleep: SleepFn | None = None
) -> EmbeddingProvider:
    if settings.embedding_provider == "none":
        raise ProviderNotConfigured("Aucun fournisseur d'embeddings configuré")
    url = _require(settings.embedding_base_url, settings.embedding_model, "Embeddings")
    check_url_allowed(url, settings)
    model = settings.embedding_model
    assert model is not None  # noqa: S101 - garanti par _require
    http = client or get_shared_client(settings)
    common = {
        "api_key": _key(settings.embedding_api_key),
        "expected_dim": settings.embedding_dim,
        "max_retries": settings.ai_max_retries,
        "sleep": sleep,
    }
    if settings.embedding_provider == "tei":
        return TEIEmbeddings(http, url, model, **common)  # type: ignore[arg-type]
    return OpenAICompatEmbeddings(http, url, model, **common)  # type: ignore[arg-type]


def build_reranker(
    settings: Settings, *, client: httpx.AsyncClient | None = None, sleep: SleepFn | None = None
) -> RerankProvider:
    if settings.rerank_provider == "none":
        raise ProviderNotConfigured("Aucun reranker configuré")
    url = _require(settings.rerank_base_url, settings.rerank_model, "Reranker")
    check_url_allowed(url, settings)
    return TEIReranker(
        client or get_shared_client(settings),
        url,
        api_key=_key(settings.rerank_api_key),
        max_retries=settings.ai_max_retries,
        sleep=sleep,
    )


def build_ocr(
    settings: Settings, *, client: httpx.AsyncClient | None = None, sleep: SleepFn | None = None
) -> OCRProvider:
    if settings.ocr_provider == "none":
        raise ProviderNotConfigured("Aucun fournisseur d'OCR configuré")
    http = client or get_shared_client(settings)
    api_key = _key(settings.ocr_api_key)
    if settings.ocr_provider == "tesseract_http":
        url = _require(settings.ocr_base_url, None, "OCR", need_model=False)
        check_url_allowed(url, settings)
        return TesseractHTTPOCR(
            http, url, api_key=api_key, max_retries=settings.ai_max_retries, sleep=sleep
        )
    url = _require(settings.ocr_base_url, settings.ocr_model, "OCR")
    check_url_allowed(url, settings)
    assert settings.ocr_model is not None  # noqa: S101 - garanti par _require
    llm = OpenAICompatLLM(
        http,
        url,
        settings.ocr_model,
        api_key=api_key,
        max_retries=settings.ai_max_retries,
        sleep=sleep,
    )
    return OpenAICompatVLMOCR(llm, settings.ocr_model)
