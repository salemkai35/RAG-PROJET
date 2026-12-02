"""Types et contrats communs de la couche fournisseurs d'IA."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ProviderError(Exception):
    """Erreur générique d'un fournisseur d'IA (réseau, indisponibilité...)."""


class ProviderNotAllowed(ProviderError):
    """Le fournisseur n'est pas autorisé par la politique de confidentialité."""


class ProviderNotConfigured(ProviderError):
    """Le fournisseur n'est pas (ou mal) configuré."""


class ProviderResponseError(ProviderError):
    """Réponse refusée (4xx) ou malformée."""


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str | list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ChatResult:
    text: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    dim: int


@dataclass(frozen=True, slots=True)
class RerankItem:
    index: int
    score: float


@dataclass(frozen=True, slots=True)
class OCRPageResult:
    text: str
    model: str
    confidence: float | None = None


class LLMProvider(Protocol):
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ChatResult: ...


class EmbeddingProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def embed(self, texts: list[str]) -> EmbeddingResult: ...


class RerankProvider(Protocol):
    async def rerank(
        self, query: str, texts: list[str], *, top_n: int | None = None
    ) -> list[RerankItem]:
        """Renvoie les éléments triés par score décroissant."""
        ...


class OCRProvider(Protocol):
    async def ocr_page(self, image_png: bytes, *, prompt: str | None = None) -> OCRPageResult: ...
