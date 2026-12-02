"""Fournisseurs pour les API compatibles OpenAI (chat, embeddings, OCR par VLM)."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from contract_rag.ai.base import (
    ChatMessage,
    ChatResult,
    EmbeddingResult,
    OCRPageResult,
)
from contract_rag.ai.http import (
    SleepFn,
    bearer_headers,
    is_number,
    malformed,
    parse_vectors,
    post_json,
)

DEFAULT_OCR_PROMPT = (
    "Transcris fidèlement le texte de cette page en Markdown. "
    "Restitue les tableaux en tableaux Markdown. "
    "N'ajoute aucun commentaire ni explication : renvoie uniquement la transcription."
)


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class OpenAICompatLLM:
    """Client ``POST {base}/chat/completions``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        max_retries: int = 3,
        sleep: SleepFn | None = None,
    ) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = bearer_headers(api_key)
        self._max_retries = max_retries
        self._sleep = sleep

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format
        data = await post_json(
            self._client,
            self._url,
            payload,
            headers=self._headers,
            max_retries=self._max_retries,
            sleep=self._sleep,
        )
        return self._parse(data)

    def _parse(self, data: object) -> ChatResult:
        if not isinstance(data, dict):
            raise malformed("objet attendu")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise malformed("champ 'choices' absent ou vide")
        message = choices[0].get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise malformed("contenu du message absent")
        usage = data.get("usage")
        prompt_tokens = completion_tokens = None
        if isinstance(usage, dict):
            prompt_tokens = _opt_int(usage.get("prompt_tokens"))
            completion_tokens = _opt_int(usage.get("completion_tokens"))
        model = data.get("model")
        return ChatResult(
            text=message["content"],
            model=model if isinstance(model, str) else self._model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )


class OpenAICompatEmbeddings:
    """Client ``POST {base}/embeddings``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        expected_dim: int | None = None,
        max_retries: int = 3,
        sleep: SleepFn | None = None,
    ) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/embeddings"
        self._model = model
        self._headers = bearer_headers(api_key)
        self._expected_dim = expected_dim
        self._max_retries = max_retries
        self._sleep = sleep

    @property
    def model(self) -> str:
        return self._model

    async def embed(self, texts: list[str]) -> EmbeddingResult:
        if not texts:
            return EmbeddingResult(vectors=[], model=self._model, dim=self._expected_dim or 0)
        data = await post_json(
            self._client,
            self._url,
            {"model": self._model, "input": texts},
            headers=self._headers,
            max_retries=self._max_retries,
            sleep=self._sleep,
        )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise malformed("champ 'data' absent")
        items: list[Any] = data["data"]
        if len(items) != len(texts):
            raise malformed("nombre de vecteurs différent du nombre de textes")
        ordered: list[object] = [None] * len(items)
        for item in items:
            if not isinstance(item, dict):
                raise malformed("élément d'embedding invalide")
            idx = item.get("index")
            if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(items):
                raise malformed("index d'embedding invalide")
            if ordered[idx] is not None:
                raise malformed("index d'embedding dupliqué")
            ordered[idx] = item.get("embedding")
        vectors = parse_vectors(ordered, expected_count=len(texts), expected_dim=self._expected_dim)
        model = data.get("model")
        return EmbeddingResult(
            vectors=vectors,
            model=model if isinstance(model, str) else self._model,
            dim=len(vectors[0]),
        )


class OpenAICompatVLMOCR:
    """OCR par modèle vision-langage via l'API de chat compatible OpenAI."""

    def __init__(self, llm: OpenAICompatLLM, model: str) -> None:
        self._llm = llm
        self._model = model

    async def ocr_page(self, image_png: bytes, *, prompt: str | None = None) -> OCRPageResult:
        encoded = base64.b64encode(image_png).decode("ascii")
        message = ChatMessage(
            role="user",
            content=[
                {"type": "text", "text": prompt or DEFAULT_OCR_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
            ],
        )
        result = await self._llm.chat([message], temperature=0.0)
        return OCRPageResult(text=result.text, model=result.model or self._model, confidence=None)


__all__ = [
    "DEFAULT_OCR_PROMPT",
    "OpenAICompatEmbeddings",
    "OpenAICompatLLM",
    "OpenAICompatVLMOCR",
    "is_number",
]
