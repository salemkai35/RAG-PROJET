"""Écriture du journal d'audit."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.models import AuditLog, AuditOutcome
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.db import get_sessionmaker
from contract_rag.core.logging import request_id_var

logger = logging.getLogger(__name__)


def _client_ip(request: Request | None) -> str | None:
    if request is None or request.client is None:
        return None
    return request.client.host  # uvicorn --proxy-headers : IP réelle transmise par Nginx


def build_entry(
    *,
    user: CurrentUser | None,
    action: str,
    resource_type: str | None = None,
    resource_id: object | None = None,
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    details: dict[str, Any] | None = None,
    request: Request | None = None,
) -> AuditLog:
    return AuditLog(
        user_id=user.id if user else None,
        actor_email=user.email if user else None,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        outcome=outcome,
        request_id=request_id_var.get(),
        client_ip=_client_ip(request),
        details=details or {},
    )


def record(session: AsyncSession, **kwargs: Any) -> None:
    """Ajoute une entrée à la transaction courante (validée avec l'action auditée)."""
    session.add(build_entry(**kwargs))


async def record_now(**kwargs: Any) -> None:
    """Écrit une entrée dans une transaction séparée (refus, erreurs) : survit au rollback."""
    try:
        async with get_sessionmaker()() as session:
            session.add(build_entry(**kwargs))
            await session.commit()
    except Exception:  # l'échec de l'audit ne doit pas masquer l'erreur d'origine
        logger.exception("échec d'écriture de l'audit", extra={"action": kwargs.get("action")})
