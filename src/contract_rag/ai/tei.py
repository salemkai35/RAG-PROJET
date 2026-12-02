"""Clients Text Embeddings Inference (embeddings et reranking).

Format TEI à vérifier sur la version déployée.
"""

from __future__ import annotations

import httpx

from contract_rag.ai.base import EmbeddingResult, RerankItem
from contract_rag.ai.http import (
    SleepFn,
    bearer_headers,
    is_number,
    malformed,
    parse_vectors,
    post_json,
)


class TEIEmbeddings:
    """``POST {base}/embed`` avec ``{"inputs": [...]}`` -> liste de vecteurs."""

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
        self._url = base_url.rstrip("/") + "/embed"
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
            {"inputs": texts},
            headers=self._headers,
            max_retries=self._max_retries,
            sleep=self._sleep,
        )
        vectors = parse_vectors(data, expected_count=len(texts), expected_dim=self._expected_dim)
        return EmbeddingResult(vectors=vectors, model=self._model, dim=len(vectors[0]))


class TEIReranker:
    """``POST {base}/rerank`` avec ``{"query", "texts"}`` -> ``[{"index", "score"}]``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        *,
        api_key: str | None = None,
        max_retries: int = 3,
        sleep: SleepFn | None = None,
    ) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + "/rerank"
        self._headers = bearer_headers(api_key)
        self._max_retries = max_retries
        self._sleep = sleep

    async def rerank(
        self, query: str, texts: list[str], *, top_n: int | None = None
    ) -> list[RerankItem]:
        if not texts:
            return []
        data = await post_json(
            self._client,
            self._url,
            {"query": query, "texts": texts},
            headers=self._headers,
            max_retries=self._max_retries,
            sleep=self._sleep,
        )
        if not isinstance(data, list):
            raise malformed("liste attendue")
        items: list[RerankItem] = []
        seen: set[int] = set()
        for entry in data:
            if not isinstance(entry, dict):
                raise malformed("élément de reranking invalide")
            idx = entry.get("index")
            score = entry.get("score")
            if (
                not isinstance(idx, int)
                or isinstance(idx, bool)
                or not 0 <= idx < len(texts)
                or idx in seen
                or not is_number(score)
            ):
                raise malformed("élément de reranking invalide")
            seen.add(idx)
            items.append(RerankItem(index=idx, score=float(score)))  # type: ignore[arg-type]
        items.sort(key=lambda it: it.score, reverse=True)
        return items[:top_n] if top_n is not None else items
