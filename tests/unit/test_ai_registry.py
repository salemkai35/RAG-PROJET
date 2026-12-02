"""Tests de la fabrique de fournisseurs."""

from __future__ import annotations

import httpx
import pytest

from contract_rag.ai.base import ProviderNotAllowed, ProviderNotConfigured
from contract_rag.ai.openai_compat import (
    OpenAICompatEmbeddings,
    OpenAICompatLLM,
    OpenAICompatVLMOCR,
)
from contract_rag.ai.registry import build_embeddings, build_llm, build_ocr, build_reranker
from contract_rag.ai.tei import TEIEmbeddings, TEIReranker
from contract_rag.ai.tesseract_http import TesseractHTTPOCR
from contract_rag.core.config import Settings

HOSTS = "ia.interne"
URL = "http://ia.interne:8000/v1"


@pytest.fixture
def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))


def test_none_raises_not_configured(client: httpx.AsyncClient) -> None:
    s = Settings(env="test")
    for build in (build_llm, build_embeddings, build_reranker, build_ocr):
        with pytest.raises(ProviderNotConfigured):
            build(s, client=client)


def test_missing_url_or_model(client: httpx.AsyncClient) -> None:
    s = Settings(env="test", ai_allowed_hosts=HOSTS, llm_provider="openai_compat", llm_model="m")
    with pytest.raises(ProviderNotConfigured):
        build_llm(s, client=client)
    s2 = Settings(
        env="test", ai_allowed_hosts=HOSTS, llm_provider="openai_compat", llm_base_url=URL
    )
    with pytest.raises(ProviderNotConfigured):
        build_llm(s2, client=client)


def test_builds_all(client: httpx.AsyncClient) -> None:
    s = Settings(
        env="test",
        ai_allowed_hosts=HOSTS,
        llm_provider="openai_compat",
        llm_base_url=URL,
        llm_model="m",
        llm_api_key="cle",  # type: ignore[arg-type]
        embedding_provider="openai_compat",
        embedding_base_url=URL,
        embedding_model="e",
        embedding_dim=3,
        rerank_provider="tei",
        rerank_base_url="http://ia.interne:8081",
        rerank_model="r",
        ocr_provider="openai_compat_vlm",
        ocr_base_url=URL,
        ocr_model="v",
    )
    assert isinstance(build_llm(s, client=client), OpenAICompatLLM)
    assert isinstance(build_embeddings(s, client=client), OpenAICompatEmbeddings)
    assert isinstance(build_reranker(s, client=client), TEIReranker)
    assert isinstance(build_ocr(s, client=client), OpenAICompatVLMOCR)


def test_tei_and_tesseract(client: httpx.AsyncClient) -> None:
    s = Settings(
        env="test",
        ai_allowed_hosts=HOSTS,
        embedding_provider="tei",
        embedding_base_url="http://ia.interne:8080",
        embedding_model="bge",
        ocr_provider="tesseract_http",
        ocr_base_url="http://ia.interne:9000",
    )
    assert isinstance(build_embeddings(s, client=client), TEIEmbeddings)
    assert isinstance(build_ocr(s, client=client), TesseractHTTPOCR)


def test_host_not_allowed(client: httpx.AsyncClient) -> None:
    s = Settings(
        env="test",
        ai_allowed_hosts=HOSTS,
        llm_provider="openai_compat",
        llm_base_url="https://api.exemple.com/v1",
        llm_model="m",
    )
    with pytest.raises(ProviderNotAllowed):
        build_llm(s, client=client)
