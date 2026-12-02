"""Liens de téléchargement signés (HMAC-SHA256, courte durée, liés à l'utilisateur).

Forme : ``/dl/{kind}/{id}?u={user_id}&exp={timestamp}&sig={hex}``. Le lien ne remplace pas
le contrôle d'accès : au téléchargement, l'API revérifie que l'utilisateur existe, est actif
et a toujours le droit d'accéder à la ressource.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlencode

from contract_rag.core.config import Settings

LinkKind = Literal["report", "document"]
_KINDS: tuple[LinkKind, ...] = ("report", "document")


class InvalidLink(Exception):
    """Lien falsifié, expiré ou mal formé."""


@dataclass(frozen=True, slots=True)
class SignedLink:
    url: str
    expires_at: int


def _signature(secret: str, kind: str, resource_id: uuid.UUID, user_id: uuid.UUID, exp: int) -> str:
    message = f"{kind}:{resource_id}:{user_id}:{exp}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign_link(
    settings: Settings,
    kind: LinkKind,
    resource_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    now: int | None = None,
) -> SignedLink:
    exp = (int(time.time()) if now is None else now) + settings.download_url_ttl_seconds
    sig = _signature(settings.require_download_secret(), kind, resource_id, user_id, exp)
    query = urlencode({"u": str(user_id), "exp": str(exp), "sig": sig})
    path = f"/dl/{kind}/{resource_id}?{query}"
    base = settings.public_url.rstrip("/")
    return SignedLink(url=f"{base}{path}" if base else path, expires_at=exp)


def verify_link(
    settings: Settings,
    kind: str,
    resource_id: uuid.UUID,
    user_id: str,
    exp: str,
    sig: str,
    *,
    now: int | None = None,
) -> uuid.UUID:
    """Renvoie l'identifiant de l'utilisateur du lien ; lève :class:`InvalidLink` sinon."""
    if kind not in _KINDS:
        raise InvalidLink("type de lien inconnu")
    try:
        uid = uuid.UUID(user_id)
        expires = int(exp)
    except ValueError as exc:
        raise InvalidLink("lien mal formé") from exc
    current = int(time.time()) if now is None else now
    if expires < current:
        raise InvalidLink("lien expiré")
    if expires - current > settings.download_url_ttl_seconds + 60:
        raise InvalidLink("durée de validité incohérente")
    expected = _signature(settings.require_download_secret(), kind, resource_id, uid, expires)
    if not hmac.compare_digest(expected, sig):
        raise InvalidLink("signature invalide")
    return uid
