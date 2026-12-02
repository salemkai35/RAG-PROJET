"""Lot 2 : import, doublons, pipeline, reprise, critères d'acceptation sur le corpus fictif."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy import func, select, update

from contract_rag.core import config as config_module
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, DocumentStatus
from contract_rag.ingestion import tasks
from contract_rag.ingestion.models import ChunkRow, DocumentPage
from contract_rag.ingestion.pipeline import (
    PermanentIngestionError,
    parse_bytes,
)
from contract_rag.parsing.chunking import chunk_document
from contract_rag.parsing.types import ParsedDocument, ParsingError
from contract_rag.worker import app as worker_app
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import (
    World,
    first_file,
    import_corpus,
    ingest_jobs,
    make_pipeline,
    upload,
)

pytestmark = pytest.mark.integration


# --- API d'import -----------------------------------------------------------------
async def test_upload_requires_write_access(
    client: httpx.AsyncClient, world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    pdf_path = first_file(corpus, "pdf")
    assert (await upload(client, {}, world.p1, pdf_path)).status_code == 401
    assert (await upload(client, world.headers("lect"), world.p1, pdf_path)).status_code == 403
    assert (await upload(client, world.headers("gest"), world.p2, pdf_path)).status_code == 403


async def test_upload_enqueues_and_detects_duplicate(
    client: httpx.AsyncClient,
    world: World,
    queue: InMemoryConnector,
    corpus: tuple[Path, list[ContractSpec]],
) -> None:
    pdf_path = first_file(corpus, "pdf")
    r = await upload(client, world.headers("gest"), world.p1, pdf_path)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False and body["enqueued"] is True
    assert body["document"]["status"] == "received"
    jobs = ingest_jobs(queue)
    assert len(jobs) == 1 and jobs[0]["priority"] == tasks.PRIORITY_INTERACTIVE

    again = await upload(client, world.headers("gest"), world.p1, pdf_path)
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["document"]["id"] == body["document"]["id"]
    assert len(ingest_jobs(queue)) == 1


async def test_duplicate_of_invisible_document_reveals_nothing(
    client: httpx.AsyncClient, world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    pdf_path = first_file(corpus, "pdf")
    assert (await upload(client, world.headers("gest"), world.p1, pdf_path)).status_code == 201
    r = await upload(client, world.headers("gest2"), world.p2, pdf_path)
    assert r.status_code == 409
    assert "id" not in r.text


async def test_rejects_unsupported_empty_and_too_large(
    client: httpx.AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h = world.headers("gest")
    txt = tmp_path / "note.pdf"
    txt.write_text("pas un PDF", encoding="utf-8")
    assert (await upload(client, h, world.p1, txt)).status_code == 415
    empty = tmp_path / "vide.pdf"
    empty.write_bytes(b"")
    assert (await upload(client, h, world.p1, empty)).status_code == 422

    monkeypatch.setenv("CRAG_MAX_UPLOAD_MB", "1")
    config_module.get_settings.cache_clear()
    big = tmp_path / "gros.pdf"
    big.write_bytes(b"%PDF-1.7\n" + b"0" * (2 * 1024 * 1024))
    assert (await upload(client, h, world.p1, big)).status_code == 413
    # Aucun objet orphelin laissé dans le stockage.
    root = Path(get_settings().storage_root)
    assert not [p for p in root.rglob("*") if p.is_file() and ".tmp" not in p.parts]


async def test_corpus_acceptance(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
    """Critères du lot 2 : 100 % indexés, doublon détecté, découpage par article ≥ 95 %."""
    await import_corpus(world, corpus)
    _, specs = corpus
    pipeline = make_pipeline()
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
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()

    def broken_chunker(doc: ParsedDocument) -> list:  # type: ignore[type-arg]
        raise RuntimeError("panne simulée")

    with pytest.raises(RuntimeError):
        await make_pipeline(chunker=broken_chunker).run(doc_id)
    async with get_sessionmaker()() as s:
        doc = await s.get(Document, doc_id)
        assert doc is not None
        assert doc.status is DocumentStatus.FAILED and doc.failed_stage == "chunking"

    calls = {"parse": 0}

    def counting_parser(data: bytes) -> ParsedDocument:
        calls["parse"] += 1
        return parse_bytes(data)

    status = await make_pipeline(parser=counting_parser, chunker=chunk_document).run(
        doc_id, attempt=2
    )
    assert status is DocumentStatus.INDEXED
    assert calls["parse"] == 0, "le parsing réussi ne doit pas être refait"


async def test_permanent_error_is_not_retried(
    world: World, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()

    def bad_parser(data: bytes) -> ParsedDocument:
        raise ParsingError("PDF corrompu")

    with pytest.raises(PermanentIngestionError):
        await make_pipeline(parser=bad_parser).run(doc_id)
    async with get_sessionmaker()() as s:
        doc = await s.get(Document, doc_id)
        assert doc is not None and doc.failed_stage == "parsing"


async def test_rerun_is_idempotent(world: World, corpus: tuple[Path, list[ContractSpec]]) -> None:
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        doc_id = (await s.scalars(select(Document.id).limit(1))).one()
    await make_pipeline().run(doc_id)

    async def count() -> int:
        async with get_sessionmaker()() as s:
            n = await s.scalar(select(func.count()).where(ChunkRow.document_id == doc_id))
            return int(n or 0)

    first = await count()
    assert first > 0
    await make_pipeline().run(doc_id)
    assert await count() == first


# --- Consultation, reprise, rattrapage ---------------------------------------------
async def test_document_visibility_and_retry(
    client: httpx.AsyncClient,
    world: World,
    queue: InMemoryConnector,
    corpus: tuple[Path, list[ContractSpec]],
) -> None:
    r = await upload(client, world.headers("gest"), world.p1, first_file(corpus, "docx"))
    doc_id = r.json()["document"]["id"]
    await make_pipeline().run(uuid.UUID(doc_id))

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
    assert len(ingest_jobs(queue)) == 1


async def test_requeue_stale_documents(
    world: World, queue: InMemoryConnector, corpus: tuple[Path, list[ContractSpec]]
) -> None:
    await import_corpus(world, corpus)
    old = datetime.now(UTC) - timedelta(hours=1)
    async with get_sessionmaker()() as s:
        ids = (await s.scalars(select(Document.id).limit(3))).all()
        await s.execute(update(Document).where(Document.id.in_(ids)).values(updated_at=old))
        await s.commit()
    assert await tasks.requeue_stale(timestamp=0) == 3
    assert await tasks.requeue_stale(timestamp=0) == 0  # déjà en file : pas de doublon de job
    assert isinstance(worker_app, App)
