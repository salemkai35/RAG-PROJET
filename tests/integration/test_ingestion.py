"""Lot 2 : import, doublons, pipeline, reprise, critères d'acceptation sur le corpus fictif."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy import func, select, update

from contract_rag.auth.identity_token import mint_identity_token
from contract_rag.auth.models import AclEntry, Permission, User, UserRole
from contract_rag.core import config as config_module
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, DocumentStatus, Project
from contract_rag.ingestion import tasks
from contract_rag.ingestion.bulk import import_directory
from contract_rag.ingestion.models import ChunkRow, DocumentPage
from contract_rag.ingestion.pipeline import (
    PermanentIngestionError,
    Pipeline,
    parse_bytes,
)
from contract_rag.main import create_app
from contract_rag.parsing.chunking import chunk_document
from contract_rag.parsing.types import ParsedDocument, ParsingError
from contract_rag.storage.factory import get_storage
from contract_rag.worker import app as worker_app
from tests.fixtures.fake_contracts import ContractSpec, generate_corpus

pytestmark = pytest.mark.integration


# --- Fixtures -------------------------------------------------------------------
@pytest.fixture(scope="session")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[ContractSpec]]:
    out = tmp_path_factory.mktemp("corpus")
    return out, generate_corpus(out, n=20, seed=42)


@pytest.fixture
def queue() -> Iterator[InMemoryConnector]:
    connector = InMemoryConnector()
    with worker_app.replace_connector(connector):
        yield connector


@pytest.fixture
def env(database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setenv("CRAG_STORAGE_ROOT", str(storage))
    config_module.get_settings.cache_clear()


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


@pytest.fixture
async def world(env: None, engine_reset: None) -> World:
    w = World()
    await w.persist()
    return w


@pytest.fixture
async def client(world: World, queue: InMemoryConnector) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(get_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def _pipeline(**kw: object) -> Pipeline:
    return Pipeline(get_sessionmaker(), get_storage(get_settings()), **kw)  # type: ignore[arg-type]


def _jobs(queue: InMemoryConnector) -> list[dict[str, object]]:
    return [j for j in queue.jobs.values() if j["task_name"] == "ingest.process_document"]


async def _upload(
    client: httpx.AsyncClient, headers: dict[str, str], project: Project, path: Path
) -> httpx.Response:
    return await client.post(
        "/v1/documents",
        headers=headers,
        data={"project_id": str(project.id), "kind": "contrat"},
        files={"file": (path.name, path.read_bytes())},
    )


def _first(corpus: tuple[Path, list[ContractSpec]], fmt: str) -> Path:
    root, specs = corpus
    spec = next(s for s in specs if s.format == fmt and not s.scanned_pages)
    return root / spec.filename


# --- API d'import -----------------------------------------------------------------
async def test_upload_requires_write_access(
    client: httpx.AsyncClient, world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    pdf_path = _first(corpus, "pdf")
    assert (await _upload(client, {}, world.p1, pdf_path)).status_code == 401
    assert (await _upload(client, world.headers("lect"), world.p1, pdf_path)).status_code == 403
    assert (await _upload(client, world.headers("gest"), world.p2, pdf_path)).status_code == 403


async def test_upload_enqueues_and_detects_duplicate(
    client: httpx.AsyncClient,
    world: World,
    queue: InMemoryConnector,
    corpus: tuple[Path, list[ContractSpec]],
) -> None:
    pdf_path = _first(corpus, "pdf")
    r = await _upload(client, world.headers("gest"), world.p1, pdf_path)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False and body["enqueued"] is True
    assert body["document"]["status"] == "received"
    jobs = _jobs(queue)
    assert len(jobs) == 1 and jobs[0]["priority"] == tasks.PRIORITY_INTERACTIVE

    again = await _upload(client, world.headers("gest"), world.p1, pdf_path)
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["document"]["id"] == body["document"]["id"]
    assert len(_jobs(queue)) == 1


async def test_duplicate_of_invisible_document_reveals_nothing(
    client: httpx.AsyncClient, world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    pdf_path = _first(corpus, "pdf")
    assert (await _upload(client, world.headers("gest"), world.p1, pdf_path)).status_code == 201
    r = await _upload(client, world.headers("gest2"), world.p2, pdf_path)
    assert r.status_code == 409
    assert "id" not in r.text


async def test_rejects_unsupported_empty_and_too_large(
    client: httpx.AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h = world.headers("gest")
    txt = tmp_path / "note.pdf"
    txt.write_text("pas un PDF", encoding="utf-8")
    assert (await _upload(client, h, world.p1, txt)).status_code == 415
    empty = tmp_path / "vide.pdf"
    empty.write_bytes(b"")
    assert (await _upload(client, h, world.p1, empty)).status_code == 422

    monkeypatch.setenv("CRAG_MAX_UPLOAD_MB", "1")
    config_module.get_settings.cache_clear()
    big = tmp_path / "gros.pdf"
    big.write_bytes(b"%PDF-1.7\n" + b"0" * (2 * 1024 * 1024))
    assert (await _upload(client, h, world.p1, big)).status_code == 413
    # Aucun objet orphelin laissé dans le stockage.
    root = Path(get_settings().storage_root)
    assert not [p for p in root.rglob("*") if p.is_file() and ".tmp" not in p.parts]


# --- Pipeline ---------------------------------------------------------------------
async def _import_corpus(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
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


async def test_corpus_acceptance(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
    """Critères du lot 2 : 100 % indexés, doublon détecté, découpage par article ≥ 95 %."""
    await _import_corpus(world, corpus)
    _, specs = corpus
    pipeline = _pipeline()
    async with get_sessionmaker()() as s:
        docs = {d.original_filename: d for d in (await s.scalars(select(Document))).all()}
    for doc in docs.values():
        assert await pipeline.run(doc.id) is DocumentStatus.INDEXED

    found = expected = 0
    async with get_sessionmaker()() as s:
        for spec in specs:
            doc = docs.get(spec.filename)
            if doc is None:  # le doublon n'a pas été créé
                continue
            refreshed = await s.get(Document, doc.id)
            assert refreshed is not None and refreshed.status is DocumentStatus.INDEXED
            refs = set(
                (
                    await s.scalars(
                        select(ChunkRow.article_ref).where(ChunkRow.document_id == doc.id)
                    )
                ).all()
            )
            # Les articles situés sur une page scannée ne sont lisibles qu'après OCR (lot 4).
            wanted = {a.number for a in spec.articles} - set(spec.scanned_article_numbers)
            found += len(wanted & refs)
            expected += len(wanted)
            ocr_pages = set(
                (
                    await s.scalars(
                        select(DocumentPage.page_no).where(
                            DocumentPage.document_id == doc.id, DocumentPage.needs_ocr
                        )
                    )
                ).all()
            )
            assert ocr_pages == set(spec.scanned_pages), spec.filename
    assert len(docs) == 19
    assert expected > 0
    assert found / expected >= 0.95, f"articles retrouvés : {found}/{expected}"


async def test_resume_from_failed_stage(
    world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    await _import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()

    def broken_chunker(doc: ParsedDocument) -> list:  # type: ignore[type-arg]
        raise RuntimeError("panne simulée")

    with pytest.raises(RuntimeError):
        await _pipeline(chunker=broken_chunker).run(doc_id)
    async with get_sessionmaker()() as s:
        doc = await s.get(Document, doc_id)
        assert doc is not None
        assert doc.status is DocumentStatus.FAILED and doc.failed_stage == "chunking"

    calls = {"parse": 0}

    def counting_parser(data: bytes) -> ParsedDocument:
        calls["parse"] += 1
        return parse_bytes(data)

    status = await _pipeline(parser=counting_parser, chunker=chunk_document).run(doc_id, attempt=2)
    assert status is DocumentStatus.INDEXED
    assert calls["parse"] == 0, "le parsing réussi ne doit pas être refait"


async def test_permanent_error_is_not_retried(
    world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    await _import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()

    def bad_parser(data: bytes) -> ParsedDocument:
        raise ParsingError("PDF corrompu")

    with pytest.raises(PermanentIngestionError):
        await _pipeline(parser=bad_parser).run(doc_id)
    async with get_sessionmaker()() as s:
        doc = await s.get(Document, doc_id)
        assert doc is not None and doc.failed_stage == "parsing"


async def test_rerun_is_idempotent(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
    await _import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()
    await _pipeline().run(doc_id)

    async def count() -> int:
        async with get_sessionmaker()() as s:
            n = await s.scalar(select(func.count()).where(ChunkRow.document_id == doc_id))
            return int(n or 0)

    first = await count()
    assert first > 0
    await _pipeline().run(doc_id)
    assert await count() == first


# --- Consultation, reprise, rattrapage ---------------------------------------------
async def test_document_visibility_and_retry(
    client: httpx.AsyncClient,
    world: World,
    queue: InMemoryConnector,
    corpus: tuple[Path, list[ContractSpec]],
) -> None:
    r = await _upload(client, world.headers("gest"), world.p1, _first(corpus, "docx"))
    doc_id = r.json()["document"]["id"]
    await _pipeline().run(uuid.UUID(doc_id))

    detail = await client.get(f"/v1/documents/{doc_id}", headers=world.headers("lect"))
    assert detail.status_code == 200
    assert detail.json()["document"]["status"] == "indexed"
    assert detail.json()["chunk_count"] > 0
    chunks = await client.get(f"/v1/documents/{doc_id}/chunks", headers=world.headers("lect"))
    assert chunks.status_code == 200 and chunks.json()
    assert (
        await client.get(f"/v1/documents/{doc_id}", headers=world.headers("out"))
    ).status_code == 404
    listed = await client.get("/v1/documents", headers=world.headers("out"))
    assert listed.json() == []

    assert (
        await client.post(f"/v1/documents/{doc_id}/retry", headers=world.headers("gest"))
    ).status_code == 409
    async with get_sessionmaker()() as s:
        await s.execute(
            update(Document)
            .where(Document.id == uuid.UUID(doc_id))
            .values(status=DocumentStatus.FAILED, failed_stage="chunking")
        )
        await s.commit()
    assert (
        await client.post(f"/v1/documents/{doc_id}/retry", headers=world.headers("lect"))
    ).status_code == 403
    queue.jobs.clear()
    r = await client.post(f"/v1/documents/{doc_id}/retry", headers=world.headers("gest"))
    assert r.status_code == 200
    assert len(_jobs(queue)) == 1


async def test_requeue_stale_documents(
    world: World, queue: InMemoryConnector, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    await _import_corpus(world, corpus)
    old = datetime.now(UTC) - timedelta(hours=1)
    async with get_sessionmaker()() as s:
        ids = (await s.scalars(select(Document.id).limit(3))).all()
        await s.execute(update(Document).where(Document.id.in_(ids)).values(updated_at=old))
        await s.commit()
    assert await tasks.requeue_stale(timestamp=0) == 3
    assert await tasks.requeue_stale(timestamp=0) == 0  # déjà en file : pas de doublon de job
    assert isinstance(worker_app, App)
