"""Tests du contrôle d'accès par document (critère d'acceptation du lot 1 : 100 %)."""

from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.auth.acl import (
    can_access_document,
    can_access_project,
    document_visibility_clause,
    project_visibility_clause,
)
from contract_rag.auth.models import AclEntry, Group, Permission, User, UserGroup, UserRole
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, Project

pytestmark = pytest.mark.integration


def _doc(project: Project, name: str) -> Document:
    digest = hashlib.sha256(name.encode()).hexdigest()
    return Document(
        project_id=project.id,
        title=name,
        original_filename=f"{name}.pdf",
        mime_type="application/pdf",
        size_bytes=10,
        sha256=digest,
        storage_key=digest,
    )


class World:
    """Jeu de données : 2 projets, 3 documents, utilisateurs de chaque rôle, 1 groupe."""

    def __init__(self) -> None:
        self.p1 = Project(id=uuid.uuid4(), code="P1", name="Projet 1")
        self.p2 = Project(id=uuid.uuid4(), code="P2", name="Projet 2")
        self.d1a = _doc(self.p1, "p1-a")
        self.d1b = _doc(self.p1, "p1-b")
        self.d2 = _doc(self.p2, "p2")
        self.group = Group(name="Équipe P1")
        self.users = {
            r: User(email=f"{r}@iap.test", display_name=r, role=role)
            for r, role in [
                ("admin", UserRole.ADMIN),
                ("lecteur_none", UserRole.LECTEUR),
                ("lecteur_p1", UserRole.LECTEUR),
                ("lecteur_grp", UserRole.LECTEUR),
                ("lecteur_doc", UserRole.LECTEUR),
                ("lecteur_write", UserRole.LECTEUR),
                ("gest_read", UserRole.GESTIONNAIRE),
                ("gest_write", UserRole.GESTIONNAIRE),
            ]
        }

    async def persist(self, session: AsyncSession) -> None:
        session.add_all([self.p1, self.p2, self.group, *self.users.values()])
        await session.flush()
        session.add_all([self.d1a, self.d1b, self.d2])
        await session.flush()
        u = self.users
        session.add_all(
            [
                UserGroup(user_id=u["lecteur_grp"].id, group_id=self.group.id),
                AclEntry(
                    project_id=self.p1.id, user_id=u["lecteur_p1"].id, permission=Permission.READ
                ),
                AclEntry(project_id=self.p1.id, group_id=self.group.id, permission=Permission.READ),
                AclEntry(
                    document_id=self.d1a.id, user_id=u["lecteur_doc"].id, permission=Permission.READ
                ),
                AclEntry(
                    project_id=self.p1.id,
                    user_id=u["lecteur_write"].id,
                    permission=Permission.WRITE,
                ),
                AclEntry(
                    project_id=self.p1.id, user_id=u["gest_read"].id, permission=Permission.READ
                ),
                AclEntry(
                    project_id=self.p1.id, user_id=u["gest_write"].id, permission=Permission.WRITE
                ),
            ]
        )
        await session.commit()

    async def principal(self, session: AsyncSession, key: str) -> CurrentUser:
        user = self.users[key]
        groups = frozenset(
            (
                await session.scalars(
                    select(UserGroup.group_id).where(UserGroup.user_id == user.id)
                )
            ).all()
        )
        return CurrentUser(user.id, user.email, user.display_name, user.role, groups)


@pytest.fixture
async def world(engine_reset: None) -> World:
    w = World()
    async with get_sessionmaker()() as session:
        await w.persist(session)
    return w


async def _visible_titles(
    session: AsyncSession, user: CurrentUser, *, write: bool = False
) -> set[str]:
    rows = await session.scalars(
        select(Document.title).where(document_visibility_clause(user, write=write))
    )
    return set(rows.all())


READ_EXPECTED = {
    "admin": {"p1-a", "p1-b", "p2"},
    "lecteur_none": set(),
    "lecteur_p1": {"p1-a", "p1-b"},
    "lecteur_grp": {"p1-a", "p1-b"},
    "lecteur_doc": {"p1-a"},
    "lecteur_write": {"p1-a", "p1-b"},
    "gest_read": {"p1-a", "p1-b"},
    "gest_write": {"p1-a", "p1-b"},
}

WRITE_EXPECTED = {
    "admin": {"p1-a", "p1-b", "p2"},
    "lecteur_none": set(),
    "lecteur_p1": set(),
    "lecteur_grp": set(),
    "lecteur_doc": set(),
    "lecteur_write": set(),  # un lecteur n'écrit jamais, même avec une ACL WRITE
    "gest_read": set(),
    "gest_write": {"p1-a", "p1-b"},
}


@pytest.mark.parametrize("key", sorted(READ_EXPECTED))
async def test_document_read_visibility(world: World, key: str) -> None:
    async with get_sessionmaker()() as session:
        user = await world.principal(session, key)
        assert await _visible_titles(session, user) == READ_EXPECTED[key]


@pytest.mark.parametrize("key", sorted(WRITE_EXPECTED))
async def test_document_write_visibility(world: World, key: str) -> None:
    async with get_sessionmaker()() as session:
        user = await world.principal(session, key)
        assert await _visible_titles(session, user, write=True) == WRITE_EXPECTED[key]


async def test_document_level_acl_does_not_grant_project(world: World) -> None:
    async with get_sessionmaker()() as session:
        user = await world.principal(session, "lecteur_doc")
        assert not await can_access_project(session, user, world.p1.id)
        assert await can_access_document(session, user, world.d1a.id)
        assert not await can_access_document(session, user, world.d1b.id)
        projects = await session.scalars(
            select(Project.code).where(project_visibility_clause(user))
        )
        assert list(projects) == []


async def test_unknown_document_is_not_accessible(world: World) -> None:
    async with get_sessionmaker()() as session:
        admin = await world.principal(session, "admin")
        assert not await can_access_document(session, admin, uuid.uuid4())


async def test_group_removal_revokes_access(world: World) -> None:
    async with get_sessionmaker()() as session:
        member = world.users["lecteur_grp"]
        link = await session.get(UserGroup, (member.id, world.group.id))
        assert link is not None
        await session.delete(link)
        await session.commit()
        user = await world.principal(session, "lecteur_grp")
        assert await _visible_titles(session, user) == set()


@pytest.mark.parametrize(
    ("key", "write", "expected"),
    [
        ("lecteur_write", True, False),  # clause réduite à FALSE : ne doit pas lever d'erreur SQL
        ("admin", True, True),  # clause réduite à TRUE
        ("gest_write", True, True),
        ("lecteur_none", False, False),
    ],
)
async def test_access_checks_with_constant_clauses(
    world: World, key: str, write: bool, expected: bool
) -> None:
    async with get_sessionmaker()() as session:
        user = await world.principal(session, key)
        assert await can_access_project(session, user, world.p1.id, write=write) is expected
        assert await can_access_document(session, user, world.d1a.id, write=write) is expected
