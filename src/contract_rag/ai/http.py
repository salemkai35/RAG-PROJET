"""Appels HTTP vers les fournisseurs : reprises avec backoff exponentiel.

Aucun en-tête d'autorisation ni contenu de document n'est journalisé.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from contract_rag.ai.base import ProviderError, ProviderResponseError

logger = logging.getLogger(__name__)

SleepFn = Callable[[float], Awaitable[None]]

BASE_DELAY = 0.5
MAX_DELAY = 8.0


def bearer_headers(api_key: str | None) -> dict[str, str]:
    """En-têtes d'authentification (vide si pas de clé)."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


async def send_with_retries(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_retries: int,
    sleep: SleepFn | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """Envoie une requête, avec reprises sur erreurs réseau, 429 et 5xx."""
    pause = sleep if sleep is not None else asyncio.sleep
    attempts = max(0, max_retries) + 1
    reason = "inconnue"
    for attempt in range(attempts):
        try:
            response = await client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            reason = f"erreur réseau ({type(exc).__name__})"
        else:
            code = response.status_code
            if code == 429 or code >= 500:
                reason = f"HTTP {code}"
            elif code >= 400:
                raise ProviderResponseError(f"Requête refusée par le fournisseur (HTTP {code})")
            else:
                return response
        if attempt < attempts - 1:
            delay = min(BASE_DELAY * 2**attempt, MAX_DELAY)
            logger.warning(
                "Appel fournisseur en échec (%s), tentative %d/%d, reprise dans %.1f s",
                reason,
                attempt + 1,
                attempts,
                delay,
            )
            await pause(delay)
    raise ProviderError(f"Fournisseur indisponible après {attempts} tentative(s) : {reason}")


def parse_json(response: httpx.Response) -> Any:
    """Décode le corps JSON ou lève ``ProviderResponseError``."""
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderResponseError("Réponse du fournisseur non JSON") from exc


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    max_retries: int,
    sleep: SleepFn | None = None,
) -> Any:
    """POST JSON avec reprises ; renvoie le JSON décodé."""
    response = await send_with_retries(
        client, "POST", url, max_retries=max_retries, sleep=sleep, json=payload, headers=headers
    )
    return parse_json(response)


def malformed(what: str) -> ProviderResponseError:
    return ProviderResponseError(f"Réponse du fournisseur malformée : {what}")


def is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_vectors(
    raw: object, *, expected_count: int, expected_dim: int | None
) -> list[list[float]]:
    """Valide une liste de vecteurs numériques (nombre et dimension)."""
    if not isinstance(raw, list) or len(raw) != expected_count:
        raise malformed("nombre de vecteurs inattendu")
    vectors: list[list[float]] = []
    for vec in raw:
        if not isinstance(vec, list) or not vec or not all(is_number(x) for x in vec):
            raise malformed("vecteur invalide")
        vectors.append([float(x) for x in vec])
    dims = {len(v) for v in vectors}
    if len(dims) > 1:
        raise malformed("dimensions de vecteurs incohérentes")
    if expected_dim is not None and dims and dims != {expected_dim}:
        raise malformed(f"dimension des vecteurs différente de {expected_dim}")
    return vectors
