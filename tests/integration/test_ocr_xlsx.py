"""Lot 4 : OCR des pages scannées (moteur simulé), XLSX, bordereaux de prix."""

from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, DocumentStatus
from contract_rag.ingestion.bulk import import_directory
from contract_rag.ingestion.models import ChunkRow, DocumentPage, PriceItemRow
from contract_rag.ingestion.pipeline import Pipeline
from contract_rag.storage.factory import get_storage
from tests.fakes import FakeOCR
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import World

pytestmark = pytest.mark.integration
Corpus = tuple[Path, list[ContractSpec]]


def _pipeline(ocr: FakeOCR | None = None) -> Pipeline:
    return Pipeline(get_sessionmaker(), get_storage(get_settings()), ocr=ocr)


async def _import(world: World, folder: Path) -> dict[str, Document]:
    report = await import_directory(
        folder,
        project_code="P1",
        actor_email="gest@iap.test",
        settings=get_settings(),
        enqueue=False,
    )
    assert not report.rejected, report.rejected
    async with get_sessionmaker()() as s:
        docs = (await s.scalars(select(Document))).all()
    return {d.original_filename: d for d in docs}


def _single(corpus: Corpus, tmp_path: Path, predicate: object) -> tuple[ContractSpec, Path]:
    root, specs = corpus
    spec = next(s for s in specs if predicate(s))  # type: ignore[operator]
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / spec.filename).write_bytes((root / spec.filename).read_bytes())
    return spec, folder


async def test_scanned_page_is_ocred_and_indexed(
    world: World, corpus: Corpus, tmp_path: Path
) -> None:
    spec, folder = _single(corpus, tmp_path, lambda s: bool(s.scanned_pages))
    number = spec.scanned_article_numbers[0]
    ocr = FakeOCR(f"ARTICLE {number} – Clause scannée\n\nLe délai de garantie est de 12 mois.")
    doc = (await _import(world, folder))[spec.filename]

    assert await _pipeline(ocr).run(doc.id) is DocumentStatus.INDEXED
    assert len(ocr.images) == len(spec.scanned_pages)
    assert all(img.startswith(b"\x89PNG") for img in ocr.images)
    async with get_sessionmaker()() as s:
        pages = (
            await s.scalars(select(DocumentPage).where(DocumentPage.document_id == doc.id))
        ).all()
        ocred = [p for p in pages if p.extraction == "ocr"]
        assert {p.page_no for p in ocred} == set(spec.scanned_pages)
        assert all(not p.needs_ocr and p.ocr_engine == "fake-ocr" for p in ocred)
        refs = set(
            await s.scalars(select(ChunkRow.article_ref).where(ChunkRow.document_id == doc.id))
        )
        assert number in refs
        final = await s.get(Document, doc.id)
        assert final is not None
        assert "OCR" not in (final.status_detail or "")  # plus aucune page en attente


async def test_low_confidence_and_missing_engine_are_reported(
    world: World, corpus: Corpus, tmp_path: Path
) -> None:
    spec, folder = _single(corpus, tmp_path, lambda s: bool(s.scanned_pages))
    doc = (await _import(world, folder))[spec.filename]
    await _pipeline(FakeOCR("texte illisible", confidence=0.2)).run(doc.id)
    async with get_sessionmaker()() as s:
        final = await s.get(Document, doc.id)
        assert final is not None and "faible confiance" in (final.status_detail or "")

    # Même fichier sans moteur OCR : signalé, sans échec.
    async with get_sessionmaker()() as s:
        await s.delete(await s.get(Document, doc.id))
        await s.commit()
    doc2 = (await _import(world, folder))[spec.filename]
    assert await _pipeline(None).run(doc2.id) is DocumentStatus.INDEXED
    async with get_sessionmaker()() as s:
        final = await s.get(Document, doc2.id)
        assert final is not None and "sans OCR" in (final.status_detail or "")


async def test_docx_bordereau_amounts_are_exact(
    world: World, corpus: Corpus, tmp_path: Path
) -> None:
    spec, folder = _single(corpus, tmp_path, lambda s: bool(s.bordereau))
    doc = (await _import(world, folder))[spec.filename]
    await _pipeline().run(doc.id)
    async with get_sessionmaker()() as s:
        items = (
            await s.scalars(
                select(PriceItemRow)
                .where(PriceItemRow.document_id == doc.id)
                .order_by(PriceItemRow.ordinal)
            )
        ).all()
    assert len(items) == len(spec.bordereau)
    for got, want in zip(items, spec.bordereau, strict=True):
        assert got.quantity == want.quantity
        assert got.unit_price == want.unit_price
        assert got.amount == want.amount
        assert got.amount_check == "ok"


def _xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BPU"
    ws.append(["Bordereau des prix unitaires - marché fictif IAP-EP-XLSX-001"])
    ws.append([])
    ws.append([])
    ws.append(["N°", "Désignation", "Unité", "Quantité", "PU HT (DA)", "Montant HT (DA)"])
    ws.append(["1", "Béton armé dosé à 350 kg/m³", "m³", 120, 25000.5, 3000060])
    ws.append(["2", "Coffrage bois", "m²", 300, 1800, 540000])
    ws.append(["3", "Acier HA (montant erroné)", "kg", 1000, 210, 999999])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


async def test_xlsx_bordereau_is_ingested(world: World, tmp_path: Path) -> None:
    folder = tmp_path / "xlsx"
    folder.mkdir()
    (folder / "bpu_fictif.xlsx").write_bytes(_xlsx_bytes())
    doc = (await _import(world, folder))["bpu_fictif.xlsx"]
    assert doc.mime_type.endswith("spreadsheetml.sheet")
    assert await _pipeline().run(doc.id) is DocumentStatus.INDEXED
    async with get_sessionmaker()() as s:
        items = (
            await s.scalars(
                select(PriceItemRow)
                .where(PriceItemRow.document_id == doc.id)
                .order_by(PriceItemRow.ordinal)
            )
        ).all()
        chunks = (await s.scalars(select(ChunkRow).where(ChunkRow.document_id == doc.id))).all()
        final = await s.get(Document, doc.id)
    assert [i.amount_check for i in items] == ["ok", "ok", "mismatch"]
    assert items[0].unit_price == Decimal("25000.50") and items[0].currency == "DZD"
    assert any(c.chunk_type == "table" for c in chunks)
    assert final is not None and "Qté × PU" in (final.status_detail or "")
