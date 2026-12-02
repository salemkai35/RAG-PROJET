"""Lot 7 : classement, rattachement des avenants, modifications, état consolidé, versions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from contract_rag.amendments.models import Amendment, AmendmentChange
from contract_rag.amendments.service import run_analysis
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, DocumentKind
from contract_rag.main import create_app
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import World, import_corpus, make_pipeline

pytestmark = pytest.mark.integration
Corpus = tuple[Path, list[ContractSpec]]


@pytest.fixture
async def analyzed(world: World, corpus: Corpus) -> dict[str, Document]:
    await import_corpus(world, corpus)
    sm = get_sessionmaker()
    async with sm() as s:
        docs = (await s.scalars(select(Document))).all()
    for doc in docs:
        await make_pipeline().run(doc.id)
    for _ in range(2):  # 2e passe : les avenants trouvent le n° extrait de leur marché
        for doc in docs:
            await run_analysis(sm, doc.id, llm=None)
    async with sm() as s:
        fresh = (await s.scalars(select(Document))).all()
    return {d.original_filename: d for d in fresh}


@pytest.fixture
async def api(analyzed: dict[str, Document]) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(get_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def _avenants(corpus: Corpus) -> list[ContractSpec]:
    return [s for s in corpus[1] if s.kind == "avenant"]


def _base_spec(corpus: Corpus, avenant: ContractSpec) -> ContractSpec:
    return next(
        s
        for s in corpus[1]
        if s.number == avenant.base_contract_number and s.kind == "contrat" and not s.duplicate_of
    )


def _base_doc(analyzed: dict[str, Document], corpus: Corpus, base_spec: ContractSpec) -> Document:
    """Document importé pour ce marché (le doublon du corpus peut avoir été importé à sa place)."""
    if base_spec.filename in analyzed:
        return analyzed[base_spec.filename]
    copy = next(s for s in corpus[1] if s.duplicate_of == base_spec.filename)
    return analyzed[copy.filename]


async def test_classification(analyzed: dict[str, Document], corpus: Corpus) -> None:
    ok = total = 0
    wrong = []
    for spec in corpus[1]:
        doc = analyzed.get(spec.filename)
        if doc is None:
            continue
        total += 1
        assert doc.kind_source == "auto"
        expected = {"contrat": DocumentKind.CONTRAT, "avenant": DocumentKind.AVENANT}.get(spec.kind)
        if expected is None or doc.kind is expected:
            ok += 1
        else:
            wrong.append((spec.filename, doc.kind.value))
    assert ok / total >= 0.9, wrong
    assert all(analyzed[a.filename].kind is DocumentKind.AVENANT for a in _avenants(corpus))


async def test_amendments_linked_with_exact_impacts(
    analyzed: dict[str, Document], corpus: Corpus
) -> None:
    for spec in _avenants(corpus):
        base_spec = _base_spec(corpus, spec)
        doc = analyzed[spec.filename]
        async with get_sessionmaker()() as s:
            a = await s.scalar(select(Amendment).where(Amendment.document_id == doc.id))
            assert a is not None
            changes = (
                await s.scalars(select(AmendmentChange).where(AmendmentChange.amendment_id == a.id))
            ).all()
        assert a.number == spec.number.rsplit("-AV", 1)[1]
        assert a.base_document_id == _base_doc(analyzed, corpus, base_spec).id
        assert a.link_status == "pending" and a.link_method == "contract_number"
        assert a.signed_date == date.fromisoformat(spec.date_signed)
        money = [c for c in changes if c.topic == "amount"]
        delay = [c for c in changes if c.topic == "duration"]
        assert money and money[0].amount_delta == spec.amount_ht
        assert money[0].new_amount == base_spec.amount_ht + spec.amount_ht
        assert delay and delay[0].duration_delta_days == Decimal(spec.duration_days)


async def test_consolidated_state_requires_validation(
    api: httpx.AsyncClient, world: World, analyzed: dict[str, Document], corpus: Corpus
) -> None:
    spec = _avenants(corpus)[0]
    base_spec = _base_spec(corpus, spec)
    base_doc, av_doc = _base_doc(analyzed, corpus, base_spec), analyzed[spec.filename]
    signed = date.fromisoformat(spec.date_signed)
    url = f"/v1/contracts/{base_doc.id}/consolidated"
    lect, gest = world.headers("lect"), world.headers("gest")

    r = await api.get(url, params={"at": signed.isoformat()}, headers=lect)
    assert r.status_code == 200, r.text
    state = r.json()["state"]
    assert Decimal(state["amount_ht"]) == base_spec.amount_ht  # avenant non validé : ignoré
    assert r.json()["pending_reviews"] > 0

    preview = (
        await api.get(
            url, params={"at": signed.isoformat(), "include_unvalidated": True}, headers=lect
        )
    ).json()["state"]
    assert Decimal(preview["amount_ht"]) == base_spec.amount_ht + spec.amount_ht

    amendments = (await api.get(f"/v1/documents/{av_doc.id}/amendments", headers=lect)).json()
    amendment = amendments[0]
    a_url = f"/v1/amendments/{amendment['id']}"
    assert (await api.patch(a_url, json={"action": "validate"}, headers=lect)).status_code == 403
    assert (await api.patch(a_url, json={"action": "validate"}, headers=gest)).status_code == 200
    for change in amendment["changes"]:
        r = await api.patch(
            f"/v1/amendment-changes/{change['id']}", json={"action": "validate"}, headers=gest
        )
        assert r.status_code == 200

    final = (await api.get(url, params={"at": signed.isoformat()}, headers=lect)).json()["state"]
    assert Decimal(final["amount_ht"]) == base_spec.amount_ht + spec.amount_ht
    assert Decimal(final["duration_days"]) == Decimal(base_spec.duration_days + spec.duration_days)
    assert [e["field"] for e in final["timeline"]] == ["amount_ht", "duration_days"] or {
        e["field"] for e in final["timeline"]
    } == {"amount_ht", "duration_days"}
    before = (
        await api.get(url, params={"at": (signed - timedelta(days=1)).isoformat()}, headers=lect)
    ).json()["state"]
    assert Decimal(before["amount_ht"]) == base_spec.amount_ht  # état avant l'avenant

    listed = (await api.get(f"/v1/documents/{base_doc.id}/amendments", headers=lect)).json()
    assert [x["document_id"] for x in listed] == [str(av_doc.id)]
    assert (await api.get(url, headers=world.headers("out"))).status_code == 404


async def test_correction_and_relink(
    api: httpx.AsyncClient, world: World, analyzed: dict[str, Document], corpus: Corpus
) -> None:
    spec = _avenants(corpus)[0]
    av_doc = analyzed[spec.filename]
    gest = world.headers("gest")
    amendment = (await api.get(f"/v1/documents/{av_doc.id}/amendments", headers=gest)).json()[0]
    money = next(c for c in amendment["changes"] if c["topic"] == "amount")
    r = await api.patch(
        f"/v1/amendment-changes/{money['id']}",
        json={"action": "correct", "amount_delta": "1000.00", "comment": "erreur de saisie"},
        headers=gest,
    )
    assert r.status_code == 200
    corrected = next(c for c in r.json()["changes"] if c["id"] == money["id"])
    assert (
        Decimal(corrected["amount_delta"]) == Decimal("1000.00")
        and corrected["status"] == "validated"
    )

    other = next(
        d
        for name, d in analyzed.items()
        if name.startswith("marche_") and d.id != amendment["base_document_id"]
    )
    r = await api.patch(
        f"/v1/amendments/{amendment['id']}",
        json={"action": "relink", "base_document_id": str(other.id)},
        headers=gest,
    )
    assert r.status_code == 200 and r.json()["base_document_id"] == str(other.id)
    assert r.json()["link_method"] == "manual"
    bad = await api.patch(
        f"/v1/amendments/{amendment['id']}",
        json={"action": "relink", "base_document_id": str(av_doc.id)},
        headers=gest,
    )
    assert bad.status_code == 422


async def test_new_version_replaces_previous(
    api: httpx.AsyncClient, world: World, analyzed: dict[str, Document], corpus: Corpus
) -> None:
    root, specs = corpus
    spec = next(s for s in specs if s.kind == "contrat" and s.filename in analyzed)
    old = analyzed[spec.filename]
    content = (root / spec.filename).read_bytes() + b"\n%% version corrigee\n"
    r = await api.post(
        "/v1/documents",
        headers=world.headers("gest"),
        data={"project_id": str(old.project_id), "replaces_document_id": str(old.id)},
        files={"file": ("v2_" + spec.filename, content)},
    )
    assert r.status_code == 201, r.text
    new = r.json()["document"]
    assert new["version_no"] == old.version_no + 1 and new["previous_version_id"] == str(old.id)
    async with get_sessionmaker()() as s:
        refreshed = await s.get(Document, old.id)
        assert refreshed is not None and refreshed.is_current is False
    again = await api.post(
        "/v1/documents",
        headers=world.headers("gest"),
        data={"project_id": str(old.project_id), "replaces_document_id": str(old.id)},
        files={"file": ("v3.pdf", content + b"x")},
    )
    assert again.status_code == 422  # déjà remplacé
    denied = await api.post(
        "/v1/documents",
        headers=world.headers("lect"),
        data={"project_id": str(old.project_id), "replaces_document_id": new["id"]},
        files={"file": ("v4.pdf", content + b"y")},
    )
    assert denied.status_code == 403
