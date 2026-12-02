"""Outils partagés des tests d'intégration (données, utilisateurs, import du corpus)."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
from procrastinate.testing import InMemoryConnector

from contract_rag.auth.identity_token import mint_identity_token
from contract_rag.auth.models import AclEntry, Permission, User, UserRole
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Project
from contract_rag.ingestion.bulk import import_directory
from contract_rag.ingestion.pipeline import (
    Pipeline,
)
from contract_rag.storage.factory import get_storage
from tests.fixtures.fake_contracts import ContractSpec


class World:
    def __init__(self) -> None:
        self.p1 = Project(id=uuid.uuid4(), code="P1", name="Projet 1")
        self.p2 = Project(id=uuid.uuid4(), code="P2", name="Projet 2")
        self.users = {
            "gest": User(email="gest@iap.test", display_name="G", role=UserRole.GESTIONNAIRE),
            "gest2": User(email="gest2@iap.test", display_name="G2", role=UserRole.GESTIONNAIRE),
            "lect": User(email="lect@iap.test", display_name="L", role=UserRole.LECTEUR),
            "out": User(email="out@iap.test", display_name="O", role=UserRole.LECTEUR),
        }

    async def persist(self) -> None:
        async with get_sessionmaker()() as s:
            s.add_all([self.p1, self.p2, *self.users.values()])
            await s.flush()
            u = self.users
            s.add_all(
                [
                    AclEntry(
                        project_id=self.p1.id, user_id=u["gest"].id, permission=Permission.WRITE
                    ),
                    AclEntry(
                        project_id=self.p2.id, user_id=u["gest2"].id, permission=Permission.WRITE
                    ),
                    AclEntry(
                        project_id=self.p1.id, user_id=u["lect"].id, permission=Permission.READ
                    ),
                ]
            )
            await s.commit()

    def headers(self, key: str) -> dict[str, str]:
        user = self.users[key]
        token = mint_identity_token(get_settings(), subject=f"owui-{key}", email=user.email)
        return {"Authorization": f"Bearer {token}"}


def make_pipeline(**kw: object) -> Pipeline:
    return Pipeline(get_sessionmaker(), get_storage(get_settings()), **kw)  # type: ignore[arg-type]


def ingest_jobs(queue: InMemoryConnector) -> list[dict[str, object]]:
    return [j for j in queue.jobs.values() if j["task_name"] == "ingest.process_document"]


async def upload(
    client: httpx.AsyncClient, headers: dict[str, str], project: Project, path: Path
) -> httpx.Response:
    return await client.post(
        "/v1/documents",
        headers=headers,
        data={"project_id": str(project.id), "kind": "contrat"},
        files={"file": (path.name, path.read_bytes())},
    )


def first_file(corpus: tuple[Path, list[ContractSpec]], fmt: str) -> Path:
    root, specs = corpus
    spec = next(s for s in specs if s.format == fmt and not s.scanned_pages)
    return root / spec.filename


async def import_corpus(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
    root, _ = corpus
    report = await import_directory(
        root,
        project_code="P1",
        actor_email="gest@iap.test",
        settings=get_settings(),
        enqueue=False,
    )
    assert len(report.created) + len(report.duplicates) == 20, report
    assert len(report.duplicates) == 1, report.duplicates
    assert not report.rejected, report.rejected
