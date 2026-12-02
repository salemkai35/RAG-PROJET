"""Tests des fournisseurs compatibles OpenAI."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable

import httpx
import pytest

from contract_rag.ai.base import ChatMessage, ProviderError, ProviderResponseError
from contract_rag.ai.openai_compat import (
    OpenAICompatEmbeddings,
    OpenAICompatLLM,
    OpenAICompatVLMOCR,
)

BASE = "http://ia.interne/v1"
PNG = b"PNGdata"


class Sleeper:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def chat_ok(text: str = "bonjour") -> dict[str, object]:
    return {
        "model": "m1",
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }


async def test_chat_success_and_auth_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=chat_ok())

    llm = OpenAICompatLLM(make_client(handler), BASE + "/", "m1", api_key="secret")
    res = await llm.chat([ChatMessage("user", "salut")], max_tokens=10)
    assert (res.text, res.model) == ("bonjour", "m1")
    assert (res.prompt_tokens, res.completion_tokens) == (3, 2)
    assert str(seen[0].url) == f"{BASE}/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer secret"
    body = json.loads(seen[0].content)
    assert body["temperature"] == 0.0 and body["max_tokens"] == 10


async def test_retry_on_503_then_success() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=chat_ok())

    sleeper = Sleeper()
    llm = OpenAICompatLLM(make_client(handler), BASE, "m1", max_retries=3, sleep=sleeper)
    assert (await llm.chat([ChatMessage("user", "x")])).text == "bonjour"
    assert calls == 3
    assert sleeper.delays == [0.5, 1.0]


async def test_retry_exhausted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    sleeper = Sleeper()
    llm = OpenAICompatLLM(make_client(handler), BASE, "m1", max_retries=2, sleep=sleeper)
    with pytest.raises(ProviderError):
        await llm.chat([ChatMessage("user", "x")])
    assert len(sleeper.delays) == 2


async def test_400_no_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "mauvaise requête"})

    sleeper = Sleeper()
    llm = OpenAICompatLLM(make_client(handler), BASE, "m1", sleep=sleeper)
    with pytest.raises(ProviderResponseError):
        await llm.chat([ChatMessage("user", "x")])
    assert calls == 1 and sleeper.delays == []


@pytest.mark.parametrize(
    "body",
    [{"choices": []}, {"foo": 1}, {"choices": [{"message": {"content": None}}]}, [1, 2]],
)
async def test_chat_malformed(body: object) -> None:
    llm = OpenAICompatLLM(make_client(lambda r: httpx.Response(200, json=body)), BASE, "m1")
    with pytest.raises(ProviderResponseError):
        await llm.chat([ChatMessage("user", "x")])


async def test_chat_non_json() -> None:
    llm = OpenAICompatLLM(make_client(lambda r: httpx.Response(200, text="<html>")), BASE, "m1")
    with pytest.raises(ProviderResponseError):
        await llm.chat([ChatMessage("user", "x")])


def emb_response(request: httpx.Request) -> httpx.Response:
    n = len(json.loads(request.content)["input"])
    # Renvoi volontairement dans le désordre.
    data = [{"index": i, "embedding": [float(i), 1.0, 2.0]} for i in reversed(range(n))]
    return httpx.Response(200, json={"data": data, "model": "e1"})


async def test_embeddings_order_and_dim() -> None:
    emb = OpenAICompatEmbeddings(make_client(emb_response), BASE, "e1", expected_dim=3)
    res = await emb.embed(["a", "b", "c"])
    assert res.dim == 3 and res.model == "e1"
    assert [v[0] for v in res.vectors] == [0.0, 1.0, 2.0]
    assert emb.model == "e1"


async def test_embeddings_wrong_dim() -> None:
    emb = OpenAICompatEmbeddings(make_client(emb_response), BASE, "e1", expected_dim=5)
    with pytest.raises(ProviderResponseError):
        await emb.embed(["a"])


async def test_embeddings_wrong_count() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    emb = OpenAICompatEmbeddings(make_client(handler), BASE, "e1")
    with pytest.raises(ProviderResponseError):
        await emb.embed(["a", "b"])


async def test_embeddings_bad_index() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 5, "embedding": [1.0]}]})

    emb = OpenAICompatEmbeddings(make_client(handler), BASE, "e1")
    with pytest.raises(ProviderResponseError):
        await emb.embed(["a"])


async def test_vlm_ocr_payload() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=chat_ok("# Titre"))

    llm = OpenAICompatLLM(make_client(handler), BASE, "vlm")
    ocr = OpenAICompatVLMOCR(llm, "vlm")
    res = await ocr.ocr_page(PNG)
    assert res.text == "# Titre" and res.confidence is None
    assert seen[0]["temperature"] == 0.0
    content = seen[0]["messages"][0]["content"]  # type: ignore[index]
    expected = "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert content[1]["image_url"]["url"] == expected
    assert "Markdown" in content[0]["text"]
