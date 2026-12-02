"""Lot 6 : comparaisons (valeurs exactes), exports Excel, liens de téléchargement signés."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import httpx
import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from contract_rag.audit.models import AuditLog
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document
from contract_rag.extraction.service import extract_document_fields
from contract_rag.main import create_app
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import World, import_corpus, make_pipeline

pytestmark = pytest.mark.integration
Corpus = tuple[Path, list[ContractSpec]]
CENT = Decimal("0.01")


@pytest.fixture
async def ready(world: World, corpus: Corpus) -> dict[str, Document]:
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        docs = (await s.scalars(select(Document))).all()
    for doc in docs:
        await make_pipeline().run(doc.id)
        await extract_document_fields(get_sessionmaker(), doc.id, llm=None)
    return {d.original_filename: d for d in docs}


@pytest.fixture
async def api(ready: dict[str, Document]) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(get_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def _two_contracts(corpus: Corpus, ready: dict[str, Document]) -> tuple[ContractSpec, ContractSpec]:
    _, specs = corpus
    duplicated = {s.duplicate_of for s in specs if s.duplicate_of}
    pool = [
        s
        for s in specs
        if s.kind == "contrat" and s.filename in ready and s.filename not in duplicated
    ]
    return pool[0], pool[1]


def _cell(payload: dict, field: str, filename: str) -> dict:
    cmp = payload["comparison"]
    ids = {d["original_filename"]: d["document_id"] for d in cmp["documents"]}
    row = next(r for r in cmp["rows"] if r["field"] == field)
    return next(c for c in row["cells"] if c["document_id"] == ids[filename])


async def test_field_comparison_values_are_exact(
    api: httpx.AsyncClient, world: World, corpus: Corpus, ready: dict[str, Document]
) -> None:
    a, b = _two_contracts(corpus, ready)
    r = await api.post(
        "/v1/compare/fields",
        json={"documents": [a.filename, b.filename], "fields": ["amount_ht", "duration"]},
        headers=world.headers("lect"),
    )
    assert r.status_code == 200, r.text
    cell = _cell(r.json(), "amount_ht", b.filename)
    dev = cell["deviation"]
    expected_abs = (b.amount_ht - a.amount_ht).quantize(CENT, ROUND_HALF_UP)
    expected_rel = ((b.amount_ht - a.amount_ht) / abs(a.amount_ht) * 100).quantize(
        CENT, ROUND_HALF_UP
    )
    assert dev["comparable"] is True
    assert Decimal(dev["absolute"]) == expected_abs
    assert Decimal(dev["relative_pct"]) == expected_rel
    ref_cell = _cell(r.json(), "amount_ht", a.filename)
    assert ref_cell["deviation"] is None
    dur = _cell(r.json(), "duration", b.filename)["deviation"]
    assert Decimal(dur["absolute"]) == Decimal(b.duration_days - a.duration_days)


async def test_ambiguous_and_unknown_references(
    api: httpx.AsyncClient, world: World, corpus: Corpus, ready: dict[str, Document]
) -> None:
    _, specs = corpus
    base = next(s for s in specs if s.kind == "avenant").base_contract_number
    assert base
    r = await api.post(
        "/v1/compare/fields",
        json={"documents": [base, "inexistant-xyz"]},
        headers=world.headers("lect"),
    )
    assert r.status_code == 409  # le marché et son avenant contiennent ce numéro
    assert len(r.json()["detail"]["candidates"]) >= 2
    a, _ = _two_contracts(corpus, ready)
    r = await api.post(
        "/v1/compare/fields",
        json={"documents": [a.filename, "inexistant-xyz"]},
        headers=world.headers("lect"),
    )
    assert r.status_code == 404
    outsider = await api.post(
        "/v1/compare/fields",
        json={"documents": [a.filename, a.filename]},
        headers=world.headers("out"),
    )
    assert outsider.status_code == 404  # aucun document visible : rien n'est révélé


async def test_export_and_signed_download(
    api: httpx.AsyncClient, world: World, corpus: Corpus, ready: dict[str, Document]
) -> None:
    a, b = _two_contracts(corpus, ready)
    r = await api.post(
        "/v1/compare/fields",
        json={"documents": [a.filename, b.filename], "export": True},
        headers=world.headers("lect"),
    )
    assert r.status_code == 200, r.text
    report = r.json()["report"]
    url = report["download_url"]
    assert url.startswith("/dl/report/")

    dl = await api.get(url)  # aucun jeton : la signature suffit
    assert dl.status_code == 200
    assert dl.headers["content-disposition"].startswith("attachment;")
    assert dl.headers["cache-control"] == "no-store"
    wb = load_workbook(io.BytesIO(dl.content))
    assert "Informations" in wb.sheetnames
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            assert all(c.data_type != "f" for c in row)  # aucune formule

    assert (await api.get(url.replace("sig=", "sig=0"))).status_code == 403
    other = (await api.get("/v1/me", headers=world.headers("gest"))).json()["id"]
    forged = (
        url.split("?")[0]
        + "?"
        + "&".join(f"u={other}" if p.startswith("u=") else p for p in url.split("?")[1].split("&"))
    )
    assert (await api.get(forged)).status_code == 403
    link = await api.get(f"/v1/reports/{report['report_id']}/link", headers=world.headers("gest"))
    assert link.status_code == 404  # rapport d'un autre utilisateur
    async with get_sessionmaker()() as s:
        actions = set((await s.scalars(select(AuditLog.action))).all())
    assert {"report.create", "download.report", "compare.fields"} <= actions


async def test_original_document_download_link(
    api: httpx.AsyncClient, world: World, corpus: Corpus, ready: dict[str, Document]
) -> None:
    root, _ = corpus
    a, _ = _two_contracts(corpus, ready)
    doc = ready[a.filename]
    link = await api.get(f"/v1/documents/{doc.id}/link", headers=world.headers("lect"))
    assert link.status_code == 200
    dl = await api.get(link.json()["download_url"])
    assert dl.status_code == 200 and dl.content == (root / a.filename).read_bytes()
    assert (
        await api.get(f"/v1/documents/{doc.id}/link", headers=world.headers("out"))
    ).status_code == 404


def _bpu(rows: list[tuple[str, str, str, int, str]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["N°", "Désignation", "Unité", "Quantité", "PU HT (DA)", "Montant HT (DA)"])
    for code, desig, unit, qty, pu in rows:
        ws.append([code, desig, unit, qty, float(pu), float(Decimal(pu) * qty)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_bordereau_comparison(api: httpx.AsyncClient, world: World, tmp_path: Path) -> None:
    folder = tmp_path / "bpu"
    folder.mkdir()
    (folder / "bpu_a.xlsx").write_bytes(
        _bpu(
            [
                ("1.1", "Béton armé dosé à 350 kg/m3", "m3", 100, "25000.00"),
                ("1.2", "Coffrage en bois", "m²", 200, "1800.00"),
                ("1.3", "Acier haute adhérence", "kg", 5000, "210.00"),
            ]
        )
    )
    (folder / "bpu_b.xlsx").write_bytes(
        _bpu(
            [
                ("01.1", "Béton armé dosé à 350 kg/m3", "m3", 110, "26250.00"),
                ("2.9", "Coffrage bois", "m2", 200, "1800.00"),
                ("1.4", "Peinture vinylique", "m2", 300, "950.00"),
            ]
        )
    )
    from contract_rag.ingestion.bulk import import_directory

    await import_directory(
        folder,
        project_code="P1",
        actor_email="gest@iap.test",
        settings=get_settings(),
        enqueue=False,
    )
    async with get_sessionmaker()() as s:
        for doc in (
            await s.scalars(select(Document).where(Document.original_filename.like("bpu_%")))
        ).all():
            await make_pipeline().run(doc.id)

    r = await api.post(
        "/v1/compare/bordereaux",
        json={"document_a": "bpu_a.xlsx", "document_b": "bpu_b.xlsx", "export": True},
        headers=world.headers("lect"),
    )
    assert r.status_code == 200, r.text
    cmp = r.json()["comparison"]
    # Totaux : A = 2 500 000 + 360 000 + 1 050 000 ; B = 2 887 500 + 360 000 + 285 000.
    assert Decimal(cmp["total_a"]) == Decimal("3910000.00")
    assert Decimal(cmp["total_b"]) == Decimal("3532500.00")
    assert Decimal(cmp["total_deviation"]["absolute"]) == Decimal("-377500.00")
    assert Decimal(cmp["total_deviation"]["relative_pct"]) == Decimal("-9.65")
    beton = next(line for line in cmp["lines"] if line["a"] and line["a"]["item_code"] == "1.1")
    assert beton["kind"] == "code"
    assert Decimal(beton["unit_price"]["absolute"]) == Decimal("1250.00")
    assert Decimal(beton["unit_price"]["relative_pct"]) == Decimal("5.00")
    assert Decimal(beton["amount"]["absolute"]) == Decimal("387500.00")
    assert cmp["only_a"] == 1 and cmp["only_b"] == 1
    assert "report" in r.json()
    dl = await api.get(r.json()["report"]["download_url"])
    assert dl.status_code == 200 and dl.content[:2] == b"PK"


async def test_report_inaccessible_after_access_revoked(
    api: httpx.AsyncClient, world: World, corpus: Corpus, ready: dict[str, Document]
) -> None:
    from sqlalchemy import delete

    from contract_rag.auth.models import AclEntry

    a, b = _two_contracts(corpus, ready)
    r = await api.post(
        "/v1/compare/fields",
        json={"documents": [a.filename, b.filename], "export": True},
        headers=world.headers("lect"),
    )
    report = r.json()["report"]
    assert (await api.get(report["download_url"])).status_code == 200
    async with get_sessionmaker()() as s:
        await s.execute(delete(AclEntry).where(AclEntry.user_id == world.users["lect"].id))
        await s.commit()
    # Le lien signé reste valide, mais les droits sur les sources sont revérifiés.
    assert (await api.get(report["download_url"])).status_code == 404
    link = await api.get(f"/v1/reports/{report['report_id']}/link", headers=world.headers("lect"))
    assert link.status_code == 404
