"""Résolution de l'utilisateur courant à partir des claims du jeton d'identité."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.auth.identity_token import IdentityClaims
from contract_rag.auth.models import User, UserGroup, UserRole
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings


class InactiveUserError(Exception):
    """Compte désactivé dans le backend."""


class IdentityConflictError(Exception):
    """L'e-mail est déjà lié à un autre identifiant Open WebUI."""


async def resolve_user(
    session: AsyncSession, claims: IdentityClaims, settings: Settings
) -> CurrentUser:
    """Trouve (ou crée) l'utilisateur. Valide la transaction.

    - Recherche par identifiant Open WebUI (``sub``), puis par e-mail.
    - Un compte inconnu est créé avec le rôle ``lecteur`` et aucune ACL : il ne voit rien
      tant qu'un administrateur ne lui a pas donné de droits. Exception : les e-mails de
      ``CRAG_BOOTSTRAP_ADMIN_EMAILS`` sont créés ``admin`` (première connexion uniquement).
    - Un e-mail déjà lié à un AUTRE ``sub`` est refusé (pas de réattribution silencieuse).
    """
    user = await session.scalar(select(User).where(User.external_id == claims.subject))
    if user is None:
        user = await session.scalar(select(User).where(User.email == claims.email))
        if user is not None:
            if user.external_id is not None and user.external_id != claims.subject:
                raise IdentityConflictError(claims.email)
            user.external_id = claims.subject
    if user is None:
        role = UserRole.ADMIN if claims.email in settings.bootstrap_admins else UserRole.LECTEUR
        user = User(
            external_id=claims.subject,
            email=claims.email,
            display_name=claims.name,
            role=role,
        )
        session.add(user)
        await session.flush()
    else:
        if claims.email != user.email:
            # L'e-mail suit l'annuaire (Open WebUI/LDAP) ; l'identité stable reste ``sub``.
            clash = await session.scalar(select(User.id).where(User.email == claims.email))
            if clash is not None and clash != user.id:
                raise IdentityConflictError(claims.email)
            user.email = claims.email
        if claims.name and claims.name != user.display_name:
            user.display_name = claims.name

    if not user.is_active:
        await session.rollback()
        raise InactiveUserError(claims.email)

    user.last_seen_at = datetime.now(UTC)
    group_ids = frozenset(
        (
            await session.scalars(select(UserGroup.group_id).where(UserGroup.user_id == user.id))
        ).all()
    )
    current = CurrentUser(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        group_ids=group_ids,
    )
    await session.commit()
    return current
