"""Dépendances FastAPI d'authentification et d'autorisation."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.models import AuditOutcome
from contract_rag.audit.service import record_now
from contract_rag.auth.identity_token import IdentityTokenError, verify_identity_token
from contract_rag.auth.models import UserRole
from contract_rag.auth.principal import CurrentUser
from contract_rag.auth.service import IdentityConflictError, InactiveUserError, resolve_user
from contract_rag.core.config import ConfigError, Settings, get_settings
from contract_rag.core.db import get_session

logger = logging.getLogger(__name__)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="authentification requise",
    headers={"WWW-Authenticate": "Bearer"},
)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _UNAUTHORIZED
    return token.strip()


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CurrentUser:
    token = _bearer(request)
    try:
        claims = verify_identity_token(token, settings)
    except ConfigError as exc:
        logger.error("secret du jeton d'identité non configuré")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "service non configuré") from exc
    except IdentityTokenError as exc:
        # Pas d'écriture en base ici (évite l'amplification par requêtes forgées) : log seulement.
        logger.warning("jeton d'identité refusé", extra={"reason": str(exc)})
        raise _UNAUTHORIZED from exc
    try:
        return await resolve_user(session, claims, settings)
    except InactiveUserError as exc:
        await record_now(
            user=None,
            action="auth.login",
            outcome=AuditOutcome.DENIED,
            details={"email": claims.email, "reason": "inactive"},
            request=request,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, "compte désactivé") from exc
    except IdentityConflictError as exc:
        await record_now(
            user=None,
            action="auth.login",
            outcome=AuditOutcome.DENIED,
            details={"email": claims.email, "reason": "identity_conflict"},
            request=request,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, "conflit d'identité") from exc


def require_roles(*roles: UserRole) -> Callable[..., Awaitable[CurrentUser]]:
    allowed = frozenset(roles)

    async def _dep(request: Request, user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in allowed:
            await record_now(
                user=user,
                action="authz.role",
                outcome=AuditOutcome.DENIED,
                details={"path": request.url.path, "required": sorted(allowed)},
                request=request,
            )
            raise HTTPException(status.HTTP_403_FORBIDDEN, "droits insuffisants")
        return user

    return _dep


require_admin = require_roles(UserRole.ADMIN)
