"""
title: Assistant Contrats
author: Contract RAG
description: Pose des questions sur les contrats via le backend Contract RAG (réponses sourcées).
version: 0.1.0
requirements:
"""

# Structure Pipe (class Pipe, Valves, pipes(), pipe(body, __user__, __event_emitter__))
# non confirmée dans la doc officielle (docs.openwebui.com inaccessible lors de l'écriture) :
# à vérifier sur Open WebUI v0.13.4.

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from typing import Any

from pydantic import BaseModel, Field

_DENIED = "Accès refusé par le service des contrats."
_GENERIC = "Le service des contrats est momentanément indisponible. Réessayez plus tard."
_DETAIL_CODES = {404, 409, 413, 415, 422}


class ServiceError(Exception):
    """Erreur destinée à l'utilisateur (message déjà nettoyé)."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_identity_token(
    secret: str, issuer: str, audience: str, user: dict | None, now: int | None = None
) -> str:
    """Fabrique le JWT HS256 d'identité (60 s) à partir de l'utilisateur Open WebUI."""
    if not user or not user.get("id") or not user.get("email"):
        raise ServiceError("Utilisateur Open WebUI non identifié : requête refusée.")
    if not secret:
        raise ServiceError(
            "La Valve IDENTITY_SECRET n'est pas renseignée : demandez à un administrateur "
            "de la configurer."
        )
    iat = int(time.time()) if now is None else now
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": str(user["id"]),
        "email": user["email"],
        "name": user.get("name", "") or "",
        "iat": iat,
        "exp": iat + 60,
    }
    if user.get("role") is not None:
        claims["owui_role"] = user.get("role")
    header = {"alg": "HS256", "typ": "JWT"}
    signing = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    )
    sig = hmac.new(secret.encode(), signing.encode("ascii"), hashlib.sha256).digest()
    return signing + "." + _b64url(sig)


def _detail_message(raw: bytes) -> str | None:
    try:
        detail = json.loads(raw.decode("utf-8", "replace")).get("detail")
    except (ValueError, AttributeError):
        return None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, list):
        parts = [str(d.get("msg", "")) for d in detail if isinstance(d, dict)]
        text = " ; ".join(p for p in parts if p)
        return text or None
    return None


def _request_sync(url: str, data: bytes | None, headers: dict[str, str], timeout: float) -> Any:
    if not url.lower().startswith(("http://", "https://")):
        raise ServiceError("API_BASE_URL invalide (http:// ou https:// attendu).")
    req = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        except Exception:
            body = b""
        if status in (401, 403):
            raise ServiceError(_DENIED) from None
        if status in _DETAIL_CODES:
            raise ServiceError(_detail_message(body) or _GENERIC) from None
        raise ServiceError(_GENERIC) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise ServiceError(_GENERIC) from None


async def call_backend(
    valves: Any, user: dict | None, method: str, path: str, payload: dict | None = None
) -> Any:
    token = make_identity_token(
        valves.IDENTITY_SECRET, valves.TOKEN_ISSUER, valves.TOKEN_AUDIENCE, user
    )
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    url = valves.API_BASE_URL.rstrip("/") + path
    req_fn = _request_sync
    if method == "GET":
        data = None
    return await asyncio.to_thread(req_fn, url, data, headers, float(valves.TIMEOUT_SECONDS))


def _last_user_text(body: dict) -> str:
    for msg in reversed(body.get("messages") or []):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        return (content or "").strip() if isinstance(content, str) else ""
    return ""


def _format_sources(citations: list[dict]) -> str:
    lines = []
    for c in citations:
        parts = [f"[{c.get('n')}] {c.get('document_title') or c.get('original_filename') or ''}"]
        start, end = c.get("page_start"), c.get("page_end")
        if start is not None:
            parts.append(f"p. {start}–{end}" if end not in (None, start) else f"p. {start}")
        if c.get("article_ref"):
            parts.append(f"Article {c['article_ref']}")
        lines.append("- " + " — ".join(parts))
    return "\n".join(lines)


class Pipe:
    class Valves(BaseModel):
        API_BASE_URL: str = Field(default="http://api:8000", description="URL du backend")
        IDENTITY_SECRET: str = Field(default="", description="Secret HS256 partagé (admin)")
        TOKEN_ISSUER: str = Field(default="open-webui", description="Claim iss")
        TOKEN_AUDIENCE: str = Field(default="contract-rag", description="Claim aud")
        TIMEOUT_SECONDS: int = Field(default=120, description="Délai maximal des appels")

    def __init__(self) -> None:
        self.valves = self.Valves()

    def pipes(self) -> list[dict]:
        return [{"id": "assistant_contrats", "name": "Assistant Contrats"}]

    async def pipe(
        self,
        body: dict,
        __user__: dict | None = None,
        __event_emitter__: Any = None,
    ) -> str:
        question = _last_user_text(body)
        if not question:
            return (
                "Posez votre question sur les contrats (ex. : « Quel est le délai de paiement ? »)."
            )
        if __event_emitter__:
            with contextlib.suppress(Exception):
                await __event_emitter__(
                    {
                        "type": "status",
                        "data": {"description": "Recherche dans les contrats…", "done": False},
                    }
                )
        try:
            res = await call_backend(
                self.valves,
                __user__,
                "POST",
                "/v1/qa",
                {"question": question, "filters": {"include_superseded": False}},
            )
        except ServiceError as exc:
            return str(exc)
        finally:
            if __event_emitter__:
                with contextlib.suppress(Exception):
                    await __event_emitter__(
                        {"type": "status", "data": {"description": "Terminé", "done": True}}
                    )
        answer = str(res.get("answer", ""))
        citations = res.get("citations") or []
        if not res.get("found") or not citations:
            return answer
        return f"{answer}\n\n**Sources**\n{_format_sources(citations)}"
