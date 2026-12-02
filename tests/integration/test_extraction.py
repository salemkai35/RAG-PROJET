"""Lot 5 : extraction structurée sourcée, validation humaine, recherche transversale."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document
from contract_rag.extraction.models import ExtractedField
from contract_rag.extraction.schema import FieldName
from contract_rag.extraction.service import extract_document_fields
from contract_rag.ingestion.models import ChunkRow
from contract_rag.main import create_app
from contract_rag.search.hybrid import hybrid_search
from contract_rag.search.schemas import FactFilters, SearchFilters
from tests.fakes import ScriptedLLM
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import World, import_corpus, make_pipeline

pytestmark = pytest.mark.integration
Corpus = tuple[Path, list[ContractSpec]]
FIELDS_CHECKED = ("contract_number", "contractor", "amount_ht", "duration", "signed_date")


@pytest.fixture
async def extracted(world: World, corpus: Corpus) -> dict[str, Document]:
    """Corpus importé, indexé (plein texte) et extrait par les règles (sans LLM)."""
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        docs = (await s.scalars(select(Document))).all()
    for doc in docs:
        await make_pipeline().run(doc.id)
        await extract_document_fields(get_sessionmaker(), doc.id, llm=None)
    return {d.original_filename: d for d in docs}


async def _selected(doc_id: object) -> dict[str, ExtractedField]:
    async with get_sessionmaker()() as s:
        rows = (
            await s.scalars(
                select(ExtractedField).where(
                    ExtractedField.document_id == doc_id, ExtractedField.is_selected.is_(True)
                )
            )
        ).all()
    return {r.field: r for r in rows}


def _expected(spec: ContractSpec, field: str) -> object:
    return {
        "contract_number": spec.number,
        "contractor": spec.company,
        "amount_ht": spec.amount_ht,
        "duration": Decimal(spec.duration_days),
        "signed_date": date.fromisoformat(spec.date_signed) if spec.date_signed else None,
    }[field]


def _matches(row: ExtractedField, field: str, want: object) -> bool:
    if field in ("contract_number", "contractor"):
        return str(want).lower() in row.value_text.lower()
    if field == "signed_date":
        return row.value_date == want
    if field == "duration":
        return row.value_num == want and row.unit == "jours"
    return row.value_num == want


async def test_field_accuracy_and_sources(extracted: dict[str, Document], corpus: Corpus) -> None:
    """Critères du lot 5 : exactitude ≥ 90 % ; 100 % des valeurs extraites ont une source."""
    _, specs = corpus
    ok = total = 0
    misses: list[str] = []
    for spec in specs:
        doc = extracted.get(spec.filename)
        if doc is None or spec.kind != "contrat":
            continue
        selected = await _selected(doc.id)
        for field in FIELDS_CHECKED:
            want = _expected(spec, field)
            if want is None:
                continue
            total += 1
            row = selected.get(field)
            if row is not None and _matches(row, field, want):
                ok += 1
            else:
                misses.append(f"{spec.filename}:{field}={row.value_text if row else None}")
    assert total > 40
    assert ok / total >= 0.90, f"exactitude {ok}/{total} ; échecs : {misses[:10]}"

    async with get_sessionmaker()() as s:
        rows = (await s.scalars(select(ExtractedField))).all()
        contents = {c.id: c.content for c in (await s.scalars(select(ChunkRow))).all()}
    sourced = [r for r in rows if r.provenance != "computed"]
    assert sourced
    assert all(r.chunk_id is not None and r.quote in contents[r.chunk_id] for r in sourced)
    assert all(0 <= r.confidence <= 1 for r in rows)


async def test_llm_fills_missing_fields_with_verified_quote(world: World, corpus: Corpus) -> None:
    await import_corpus(world, corpus)
    async with get_sessionmaker()() as s:
        # L'import en masse ne type pas les documents : on choisit un marché par son nom.
        doc = (
            await s.scalars(
                select(Document)
                .where(Document.original_filename.like("marche\\_%"))
                .order_by(Document.original_filename)
            )
        ).first()
        assert doc is not None
    await make_pipeline().run(doc.id)
    async with get_sessionmaker()() as s:
        first = (
            await s.scalars(
                select(ChunkRow).where(ChunkRow.document_id == doc.id).order_by(ChunkRow.ordinal)
            )
        ).first()
    assert first is not None
    quote = first.content.split("\n")[0][:80]
    reply = json.dumps(
        {
            "fields": [
                {
                    "field": "object",
                    "value": quote,
                    "extrait": 1,
                    "citation": quote,
                    "nature": "explicite",
                },
                {
                    "field": "object",
                    "value": "inventé",
                    "extrait": 1,
                    "citation": "phrase absente",
                    "nature": "explicite",
                },
            ]
        }
    )
    llm = ScriptedLLM(reply)
    report = await extract_document_fields(get_sessionmaker(), doc.id, llm=llm)
    if "object" not in report.llm_fields:
        pytest.skip("les règles ont déjà trouvé l'objet : chemin LLM non exercé pour ce champ")
    selected = await _selected(doc.id)
    assert selected["object"].extractor.startswith("llm:")
    assert selected["object"].quote == quote


@pytest.fixture
async def api(extracted: dict[str, Document]) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(get_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def _first_contract(
    extracted: dict[str, Document], corpus: Corpus
) -> tuple[ContractSpec, Document]:
    _, specs = corpus
    for spec in specs:
        if spec.kind == "contrat" and spec.filename in extracted:
            return spec, extracted[spec.filename]
    raise AssertionError


async def test_review_workflow(
    api: httpx.AsyncClient, world: World, extracted: dict[str, Document], corpus: Corpus
) -> None:
    spec, doc = _first_contract(extracted, corpus)
    fields = (await api.get(f"/v1/documents/{doc.id}/fields", headers=world.headers("lect"))).json()
    amount = next(f for f in fields if f["field"] == "amount_ht")
    assert amount["label"] == "Montant HT" and amount["quote"]

    url = f"/v1/fields/{amount['id']}"
    assert (
        await api.patch(url, json={"action": "validate"}, headers=world.headers("lect"))
    ).status_code == 403
    assert (
        await api.patch(url, json={"action": "validate"}, headers=world.headers("out"))
    ).status_code == 404

    r = await api.patch(
        url,
        json={"action": "correct", "value": "15 000 000,00 DA", "comment": "avenant intégré"},
        headers=world.headers("gest"),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "corrected" and Decimal(body["value_num"]) == Decimal("15000000.00")
    assert body["original_value_text"] == amount["value_text"]
    bad = await api.patch(
        url, json={"action": "correct", "value": "beaucoup"}, headers=world.headers("gest")
    )
    assert bad.status_code == 422

    # Une nouvelle extraction ne remplace pas une valeur corrigée par un humain.
    await extract_document_fields(get_sessionmaker(), doc.id, llm=None)
    assert (await _selected(doc.id))["amount_ht"].value_num == Decimal("15000000.00")

    # Rejet : la valeur n'est plus retenue et n'est pas reproposée.
    duration = (await _selected(doc.id))["duration"]
    r = await api.patch(
        f"/v1/fields/{duration.id}", json={"action": "reject"}, headers=world.headers("gest")
    )
    assert r.status_code == 200 and r.json()["is_selected"] is False
    await extract_document_fields(get_sessionmaker(), doc.id, llm=None)
    again = (await _selected(doc.id)).get("duration")
    assert again is None or again.value_text != duration.value_text
    del spec


async def test_transversal_search(
    api: httpx.AsyncClient, world: World, extracted: dict[str, Document], corpus: Corpus
) -> None:
    spec, _ = _first_contract(extracted, corpus)
    h = world.headers("lect")
    word = spec.company.split()[0]
    r = await api.post("/v1/contracts/search", json={"facts": {"contractor": word}}, headers=h)
    assert r.status_code == 200
    names = {row["original_filename"] for row in r.json()}
    assert spec.filename in names
    assert all(word.lower() in row["facts"]["contractor"]["value_text"].lower() for row in r.json())

    amount = spec.amount_ht
    r = await api.post(
        "/v1/contracts/search",
        json={"facts": {"amount_ht_min": str(amount), "amount_ht_max": str(amount)}},
        headers=h,
    )
    assert spec.filename in {row["original_filename"] for row in r.json()}
    assert all(Decimal(row["facts"]["amount_ht"]["value_num"]) == amount for row in r.json())

    r = await api.post(
        "/v1/contracts/search",
        json={
            "facts": {
                "duration_days_max": spec.duration_days,
                "duration_days_min": spec.duration_days,
            }
        },
        headers=h,
    )
    assert spec.filename in {row["original_filename"] for row in r.json()}

    signed = date.fromisoformat(spec.date_signed)
    r = await api.post(
        "/v1/contracts/search",
        json={"facts": {"signed_from": signed.isoformat(), "signed_to": signed.isoformat()}},
        headers=h,
    )
    assert spec.filename in {row["original_filename"] for row in r.json()}

    outsider = await api.post("/v1/contracts/search", json={}, headers=world.headers("out"))
    assert outsider.json() == []


async def test_hybrid_search_with_fact_filters(
    extracted: dict[str, Document], corpus: Corpus
) -> None:
    spec, doc = _first_contract(extracted, corpus)
    from tests.integration.test_search_qa import _principal

    user = await _principal("lect@iap.test")
    async with get_sessionmaker()() as s:
        res = await hybrid_search(
            s,
            user,
            "pénalités de retard",
            filters=SearchFilters(
                facts=FactFilters(amount_ht_min=spec.amount_ht, amount_ht_max=spec.amount_ht)
            ),
            limit=20,
            embedder=None,
            reranker=None,
            settings=get_settings(),
        )
    assert res.hits and {h.document_id for h in res.hits} == {doc.id}
    assert FieldName.AMOUNT_HT.value == "amount_ht"
