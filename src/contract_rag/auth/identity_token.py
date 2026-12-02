"""Jeton d'identité émis par les Pipe/Tools Open WebUI et vérifié par l'API.

Format : JWT HS256 signé avec un secret partagé (paramètre « Valve » réservé aux
administrateurs côté Open WebUI). Durée de vie très courte (≤ 120 s par défaut).

Claims obligatoires : ``iss``, ``aud``, ``sub`` (id utilisateur Open WebUI),
``email``, ``iat``, ``exp``. Facultatifs : ``name``, ``owui_role``.

Le rôle Open WebUI est seulement journalisé : les droits métier sont décidés
exclusivement par le backend (table ``users`` et ACL).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import jwt

from contract_rag.core.config import Settings

_ALGORITHM = "HS256"
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")


class IdentityTokenError(Exception):
    """Jeton absent, invalide, expiré ou non conforme."""


@dataclass(frozen=True, slots=True)
class IdentityClaims:
    subject: str
    email: str
    name: str
    owui_role: str | None
    issued_at: int
    expires_at: int


def mint_identity_token(
    settings: Settings,
    *,
    subject: str,
    email: str,
    name: str = "",
    owui_role: str | None = None,
    ttl_seconds: int = 60,
    now: int | None = None,
) -> str:
    """Émet un jeton (tests, CLI d'administration ; même algorithme que le Tool Open WebUI)."""
    issued = int(time.time()) if now is None else now
    payload: dict[str, object] = {
        "iss": settings.identity_token_issuer,
        "aud": settings.identity_token_audience,
        "sub": subject,
        "email": email,
        "name": name,
        "iat": issued,
        "exp": issued + ttl_seconds,
    }
    if owui_role is not None:
        payload["owui_role"] = owui_role
    return jwt.encode(payload, settings.require_identity_secret(), algorithm=_ALGORITHM)


def verify_identity_token(
    token: str, settings: Settings, *, now: int | None = None
) -> IdentityClaims:
    secret = settings.require_identity_secret()
    leeway = settings.identity_token_leeway_seconds
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise IdentityTokenError("jeton mal formé") from exc
    if header.get("alg") != _ALGORITHM:
        raise IdentityTokenError("algorithme non autorisé")

    options: dict[str, object] = {"require": ["iss", "aud", "sub", "email", "iat", "exp"]}
    if now is not None:
        # Vérification temporelle faite manuellement ci-dessous (horloge injectée pour les tests).
        options.update(verify_exp=False, verify_iat=False, verify_nbf=False)
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[_ALGORITHM],
            audience=settings.identity_token_audience,
            issuer=settings.identity_token_issuer,
            leeway=leeway,
            options=options,  # type: ignore[arg-type]
        )
    except jwt.ExpiredSignatureError as exc:
        raise IdentityTokenError("jeton expiré") from exc
    except jwt.PyJWTError as exc:
        raise IdentityTokenError("jeton invalide") from exc

    iat, exp = claims["iat"], claims["exp"]
    if not isinstance(iat, int) or not isinstance(exp, int):
        raise IdentityTokenError("iat/exp doivent être des entiers")
    current = int(time.time()) if now is None else now
    if exp + leeway < current:
        raise IdentityTokenError("jeton expiré")
    if iat - leeway > current:
        raise IdentityTokenError("jeton émis dans le futur")
    if exp - iat > settings.identity_token_max_ttl_seconds:
        raise IdentityTokenError("durée de vie du jeton trop longue")

    sub, email = claims["sub"], claims["email"]
    if not isinstance(sub, str) or not sub or len(sub) > 255:
        raise IdentityTokenError("sub invalide")
    if not isinstance(email, str) or not _EMAIL_RE.match(email):
        raise IdentityTokenError("email invalide")
    name = claims.get("name") or ""
    owui_role = claims.get("owui_role")
    return IdentityClaims(
        subject=sub,
        email=email.strip().lower(),
        name=str(name)[:255],
        owui_role=str(owui_role)[:32] if owui_role is not None else None,
        issued_at=iat,
        expires_at=exp,
    )
