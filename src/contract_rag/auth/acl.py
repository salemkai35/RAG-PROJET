"""Contrôle d'accès par document, appliqué en SQL.

Règles :
- ``admin`` : accès total.
- Sinon, un document est lisible si une entrée ACL (READ ou WRITE) vise l'utilisateur
  ou l'un de ses groupes, sur le document lui-même ou sur son projet.
- L'écriture exige un rôle ``admin``/``gestionnaire`` ET une entrée ACL WRITE :
  un ``lecteur`` ne peut jamais écrire, même avec une ACL WRITE.

TOUTE requête métier sur les documents (et plus tard sur les passages indexés)
doit être filtrée par :func:`document_visibility_clause`. C'est l'unique point
d'application, couvert par des tests d'intégration.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, Select, exists, false, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.auth.models import AclEntry, Permission
from contract_rag.auth.principal import CurrentUser
from contract_rag.documents.models import Document, Project

_READ_PERMS = (Permission.READ, Permission.WRITE)


def _principal_clause(user: CurrentUser) -> ColumnElement[bool]:
    clauses: list[ColumnElement[bool]] = [AclEntry.user_id == user.id]
    if user.group_ids:
        clauses.append(AclEntry.group_id.in_(sorted(user.group_ids)))
    return or_(*clauses)


def _perm_clause(write: bool) -> ColumnElement[bool]:
    if write:
        return AclEntry.permission == Permission.WRITE
    return AclEntry.permission.in_(_READ_PERMS)


def document_visibility_clause(
    user: CurrentUser, *, write: bool = False, document: type[Document] = Document
) -> ColumnElement[bool]:
    """Condition SQL à appliquer à toute requête portant sur ``documents``."""
    if user.is_admin:
        return true()
    if write and not user.can_write:
        return false()
    acl_match = exists().where(
        _principal_clause(user),
        _perm_clause(write),
        or_(
            AclEntry.document_id == document.id,
            AclEntry.project_id == document.project_id,
        ),
    )
    return acl_match


def project_visibility_clause(user: CurrentUser, *, write: bool = False) -> ColumnElement[bool]:
    """Projets accessibles au niveau projet (une ACL sur un seul document ne suffit pas)."""
    if user.is_admin:
        return true()
    if write and not user.can_write:
        return false()
    return exists().where(
        _principal_clause(user),
        _perm_clause(write),
        AclEntry.project_id == Project.id,
    )


def readable_documents(user: CurrentUser) -> Select[Document]:
    return select(Document).where(document_visibility_clause(user))


async def can_access_document(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID, *, write: bool = False
) -> bool:
    # FROM explicite : la clause peut se réduire à TRUE/FALSE (admin, lecteur en écriture).
    stmt = (
        select(Document.id)
        .where(Document.id == document_id, document_visibility_clause(user, write=write))
        .limit(1)
    )
    return (await session.scalar(stmt)) is not None


async def can_access_project(
    session: AsyncSession, user: CurrentUser, project_id: uuid.UUID, *, write: bool = False
) -> bool:
    stmt = (
        select(Project.id)
        .where(Project.id == project_id, project_visibility_clause(user, write=write))
        .limit(1)
    )
    return (await session.scalar(stmt)) is not None
