"""Routes API v1 du lot 1 : identité, projets, groupes, utilisateurs, ACL."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.api.schemas import (
    AclIn,
    AclOut,
    GroupIn,
    GroupOut,
    MembershipIn,
    MeOut,
    ProjectIn,
    ProjectOut,
    UserOut,
    UserPatch,
)
from contract_rag.audit.service import record
from contract_rag.auth.acl import project_visibility_clause
from contract_rag.auth.deps import get_current_user, require_admin
from contract_rag.auth.models import AclEntry, Group, User, UserGroup
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.db import get_session
from contract_rag.documents.models import Document, Project

router = APIRouter(prefix="/v1")
admin = APIRouter(prefix="/v1/admin", tags=["administration"])


async def _commit_or_409(session: AsyncSession, message: str) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, message) from exc


async def _flush_or_409(session: AsyncSession, message: str) -> None:
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, message) from exc


# --- Identité ----------------------------------------------------------------
@router.get("/me", response_model=MeOut, tags=["identité"])
async def me(user: CurrentUser = Depends(get_current_user)) -> MeOut:
    return MeOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        group_ids=sorted(user.group_ids),
    )


# --- Projets -----------------------------------------------------------------
@router.get("/projects", response_model=list[ProjectOut], tags=["projets"])
async def list_projects(
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[Project]:
    stmt = select(Project).where(project_visibility_clause(user)).order_by(Project.code)
    return list((await session.scalars(stmt)).all())


@admin.post("/projects", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectIn,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> Project:
    project = Project(code=body.code, name=body.name, description=body.description)
    session.add(project)
    await _flush_or_409(session, "code de projet déjà utilisé")
    record(
        session,
        user=user,
        action="project.create",
        resource_type="project",
        resource_id=project.id,
        details={"code": body.code},
        request=request,
    )
    await _commit_or_409(session, "code de projet déjà utilisé")
    return project


# --- Utilisateurs ------------------------------------------------------------
@admin.get("/users", response_model=list[UserOut])
async def list_users(
    _: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)
) -> list[User]:
    return list((await session.scalars(select(User).order_by(User.email))).all())


@admin.patch("/users/{user_id}", response_model=UserOut)
async def patch_user(
    user_id: uuid.UUID,
    body: UserPatch,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> User:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "utilisateur introuvable")
    if target.id == user.id and (body.role is not None or body.is_active is False):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "modification de son propre compte refusée"
        )
    changes = body.model_dump(exclude_none=True)
    for key, value in changes.items():
        setattr(target, key, value)
    record(
        session,
        user=user,
        action="user.update",
        resource_type="user",
        resource_id=target.id,
        details={k: str(v) for k, v in changes.items()},
        request=request,
    )
    await session.commit()
    return target


# --- Groupes -----------------------------------------------------------------
@admin.post("/groups", response_model=GroupOut, status_code=status.HTTP_201_CREATED)
async def create_group(
    body: GroupIn,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> Group:
    group = Group(name=body.name, description=body.description)
    session.add(group)
    await _flush_or_409(session, "nom de groupe déjà utilisé")
    record(
        session,
        user=user,
        action="group.create",
        resource_type="group",
        resource_id=group.id,
        details={"name": body.name},
        request=request,
    )
    await _commit_or_409(session, "nom de groupe déjà utilisé")
    return group


@admin.get("/groups", response_model=list[GroupOut])
async def list_groups(
    _: CurrentUser = Depends(require_admin), session: AsyncSession = Depends(get_session)
) -> list[Group]:
    return list((await session.scalars(select(Group).order_by(Group.name))).all())


@admin.post("/groups/{group_id}/members", status_code=status.HTTP_204_NO_CONTENT)
async def add_member(
    group_id: uuid.UUID,
    body: MembershipIn,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> Response:
    if await session.get(Group, group_id) is None or await session.get(User, body.user_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "groupe ou utilisateur introuvable")
    session.add(UserGroup(user_id=body.user_id, group_id=group_id))
    record(
        session,
        user=user,
        action="group.add_member",
        resource_type="group",
        resource_id=group_id,
        details={"user_id": str(body.user_id)},
        request=request,
    )
    await _commit_or_409(session, "déjà membre")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@admin.delete("/groups/{group_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    group_id: uuid.UUID,
    member_id: uuid.UUID,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> Response:
    link = await session.get(UserGroup, (member_id, group_id))
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "appartenance introuvable")
    await session.delete(link)
    record(
        session,
        user=user,
        action="group.remove_member",
        resource_type="group",
        resource_id=group_id,
        details={"user_id": str(member_id)},
        request=request,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- ACL ---------------------------------------------------------------------
@admin.post("/acl", response_model=AclOut, status_code=status.HTTP_201_CREATED)
async def grant(
    body: AclIn,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> AclEntry:
    target_model: type[Project] | type[Document] = Project if body.project_id else Document
    target_id = body.project_id or body.document_id
    principal_model: type[User] | type[Group] = User if body.user_id else Group
    principal_id = body.user_id or body.group_id
    if await session.get(target_model, target_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "cible introuvable")
    if await session.get(principal_model, principal_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "principal introuvable")
    entry = AclEntry(**body.model_dump(), created_by=user.id)
    session.add(entry)
    await _flush_or_409(session, "droit déjà accordé")
    record(
        session,
        user=user,
        action="acl.grant",
        resource_type="acl",
        resource_id=entry.id,
        details=body.model_dump(mode="json"),
        request=request,
    )
    await _commit_or_409(session, "droit déjà accordé")
    return entry


@admin.get("/acl", response_model=list[AclOut])
async def list_acl(
    project_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
    _: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[AclEntry]:
    stmt = select(AclEntry).order_by(AclEntry.created_at)
    if project_id:
        stmt = stmt.where(AclEntry.project_id == project_id)
    if document_id:
        stmt = stmt.where(AclEntry.document_id == document_id)
    return list((await session.scalars(stmt)).all())


@admin.delete("/acl/{acl_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke(
    acl_id: uuid.UUID,
    request: Request,
    user: CurrentUser = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> Response:
    entry = await session.get(AclEntry, acl_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "droit introuvable")
    snapshot = AclOut.model_validate(entry).model_dump(mode="json")
    await session.delete(entry)
    record(
        session,
        user=user,
        action="acl.revoke",
        resource_type="acl",
        resource_id=acl_id,
        details=snapshot,
        request=request,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
