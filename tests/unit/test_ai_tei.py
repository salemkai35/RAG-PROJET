"""Tests des clients TEI et Tesseract HTTP."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from contract_rag.ai.base import ProviderResponseError
from contract_rag.ai.tei import TEIEmbeddings, TEIReranker
from contract_rag.ai.tesseract_http import TesseractHTTPOCR

BASE = "http://tei.interne"


async def no_sleep(delay: float) -> None:
    return None


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_tei_embed_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/embed"
        assert json.loads(request.content) == {"inputs": ["a", "b"]}
        return httpx.Response(200, json=[[1, 2], [3, 4]])

    emb = TEIEmbeddings(make_client(handler), BASE, "bge", expected_dim=2)
    res = await emb.embed(["a", "b"])
    assert res.vectors == [[1.0, 2.0], [3.0, 4.0]] and res.dim == 2 and res.model == "bge"


async def test_tei_embed_retry_503() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503) if calls == 1 else httpx.Response(200, json=[[1.0]])

    emb = TEIEmbeddings(make_client(handler), BASE, "bge", sleep=no_sleep)
    assert (await emb.embed(["a"])).dim == 1 and calls == 2


async def test_tei_embed_wrong_dim_and_malformed() -> None:
    emb = TEIEmbeddings(
        make_client(lambda r: httpx.Response(200, json=[[1.0, 2.0]])), BASE, "bge", expected_dim=3
    )
    with pytest.raises(ProviderResponseError):
        await emb.embed(["a"])
    emb2 = TEIEmbeddings(make_client(lambda r: httpx.Response(200, json={"x": 1})), BASE, "bge")
    with pytest.raises(ProviderResponseError):
        await emb2.embed(["a"])


async def test_tei_embed_400() -> None:
    emb = TEIEmbeddings(make_client(lambda r: httpx.Response(400)), BASE, "bge", sleep=no_sleep)
    with pytest.raises(ProviderResponseError):
        await emb.embed(["a"])


async def test_tei_rerank_sorted_and_top_n() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rerank"
        assert json.loads(request.content) == {"query": "q", "texts": ["a", "b", "c"]}
        return httpx.Response(
            200,
            json=[
                {"index": 0, "score": 0.1},
                {"index": 2, "score": 0.9},
                {"index": 1, "score": 0.5},
            ],
        )

    rr = TEIReranker(make_client(handler), BASE)
    res = await rr.rerank("q", ["a", "b", "c"])
    assert [i.index for i in res] == [2, 1, 0]
    assert [i.index for i in await rr.rerank("q", ["a", "b", "c"], top_n=1)] == [2]


@pytest.mark.parametrize(
    "body", [{"a": 1}, [{"index": 9, "score": 1.0}], [{"index": 0}], [{"index": 0, "score": "x"}]]
)
async def test_tei_rerank_malformed(body: object) -> None:
    rr = TEIReranker(make_client(lambda r: httpx.Response(200, json=body)), BASE)
    with pytest.raises(ProviderResponseError):
        await rr.rerank("q", ["a"])


async def test_tesseract_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/ocr"
        assert b'name="lang"' in request.content and b"fra" in request.content
        assert b'name="file"' in request.content
        return httpx.Response(200, json={"text": "Bonjour", "confidence": 91.5})

    res = await TesseractHTTPOCR(make_client(handler), BASE).ocr_page(b"png")
    assert (res.text, res.confidence, res.model) == ("Bonjour", 91.5, "tesseract")


async def test_tesseract_null_confidence_retry_and_malformed() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(502)
        return httpx.Response(200, json={"text": "ok", "confidence": None})

    ocr = TesseractHTTPOCR(make_client(handler), BASE, sleep=no_sleep)
    assert (await ocr.ocr_page(b"png")).confidence is None and calls == 2
    bad = TesseractHTTPOCR(make_client(lambda r: httpx.Response(200, json={"t": 1})), BASE)
    with pytest.raises(ProviderResponseError):
        await bad.ocr_page(b"png")
