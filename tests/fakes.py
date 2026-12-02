"""Fournisseurs IA simulés et déterministes (tests sans réseau)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from contract_rag.ai.base import (
    ChatMessage,
    ChatResult,
    EmbeddingResult,
    OCRPageResult,
    RerankItem,
)
from contract_rag.search.text import fold

_WORD = re.compile(r"\w{3,}")


class FakeEmbedder:
    """Sac de mots haché : deux textes partageant des mots ont des vecteurs proches."""

    def __init__(self, dim: int = 1024, model: str = "fake-embed") -> None:
        self.dim = dim
        self._model = model
        self.calls = 0

    @property
    def model(self) -> str:
        return self._model

    def vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in _WORD.findall(fold(text).lower()):
            h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str]) -> EmbeddingResult:
        self.calls += 1
        return EmbeddingResult([self.vector(t) for t in texts], self._model, self.dim)


class FakeReranker:
    """Score = proportion des mots de la requête présents dans le passage."""

    async def rerank(
        self, query: str, texts: list[str], *, top_n: int | None = None
    ) -> list[RerankItem]:
        q = set(_WORD.findall(fold(query).lower()))
        items = []
        for i, t in enumerate(texts):
            words = set(_WORD.findall(fold(t).lower()))
            items.append(RerankItem(i, len(q & words) / (len(q) or 1)))
        items.sort(key=lambda it: -it.score)
        return items[:top_n] if top_n else items


class ScriptedLLM:
    """Renvoie une réponse fixée (ou calculée) et mémorise les messages reçus."""

    def __init__(self, reply: str = "Selon le contrat, voir l'extrait [1].") -> None:
        self.reply = reply
        self.calls: list[list[ChatMessage]] = []

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ChatResult:
        self.calls.append(messages)
        return ChatResult(self.reply, "scripted-llm")


class FakeOCR:
    """OCR simulé : renvoie un texte fixé (ou fourni par page) et une confiance."""

    def __init__(self, text: str, confidence: float | None = 0.95, model: str = "fake-ocr") -> None:
        self.text = text
        self.confidence = confidence
        self.model = model
        self.images: list[bytes] = []

    async def ocr_page(self, image_png: bytes, *, prompt: str | None = None) -> OCRPageResult:
        self.images.append(image_png)
        return OCRPageResult(self.text, self.model, self.confidence)
