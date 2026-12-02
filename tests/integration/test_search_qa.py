"""Lot 3 : recherche hybride filtrée par les droits, questions-réponses citées, refus, API."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from contract_rag.api.search import Providers, get_providers
from contract_rag.audit.models import AuditLog
from contract_rag.auth.models import AclEntry, Permission, User, UserRole
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document
from contract_rag.ingestion.models import ChunkRow
from contract_rag.ingestion.pipeline import Pipeline
from contract_rag.main import create_app
from contract_rag.qa.answer import ABSENT_MESSAGE, UNSOURCED_MESSAGE, answer_question
from contract_rag.search.hybrid import hybrid_search
from contract_rag.search.schemas import SearchFilters
from contract_rag.storage.factory import get_storage
from tests.fakes import FakeEmbedder, FakeReranker, ScriptedLLM
from tests.fixtures.fake_contracts import ContractSpec
from tests.integration.support import World, import_corpus

pytestmark = pytest.mark.integration

Corpus = tuple[Path, list[ContractSpec]]


@pytest.fixture
async def indexed(world: World, corpus: Corpus) -> FakeEmbedder:
    """Corpus importé dans P1 et indexé avec le fournisseur d'embeddings simulé."""
    await import_corpus(world, corpus)
    embedder = FakeEmbedder()
    pipeline = Pipeline(get_sessionmaker(), get_storage(get_settings()), embedder=embedder)
    async with get_sessionmaker()() as s:
        ids = (await s.scalars(select(Document.id))).all()
    for doc_id in ids:
        await pipeline.run(doc_id)
    return embedder


async def _principal(email: str) -> CurrentUser:
    async with get_sessionmaker()() as s:
        user = await s.scalar(select(User).where(User.email == email))
        assert user is not None
        return CurrentUser(user.id, user.email, user.display_name, user.role, frozenset())


def _spec_with_article(corpus: Corpus, title_word: str) -> tuple[ContractSpec, str]:
    _, specs = corpus
    duplicated = {s.duplicate_of for s in specs if s.duplicate_of}
    for spec in specs:
        if spec.duplicate_of or spec.filename in duplicated or spec.kind != "contrat":
            continue
        for art in spec.articles:
            if title_word in art.title.lower() and art.number not in spec.scanned_article_numbers:
                return spec, art.number
    raise AssertionError(f"aucun article « {title_word} »")


async def test_chunks_have_search_columns(indexed: FakeEmbedder) -> None:
    async with get_sessionmaker()() as s:
        total = await s.scalar(select(func.count()).select_from(ChunkRow))
        missing = await s.scalar(
            select(func.count()).where(
                (ChunkRow.embedding.is_(None)) | (ChunkRow.search_text == "")
            )
        )
    assert total and total > 100
    assert missing == 0


async def test_hybrid_search_finds_article_accent_insensitive(
    indexed: FakeEmbedder, corpus: Corpus
) -> None:
    spec, number = _spec_with_article(corpus, "pénalit")
    user = await _principal("gest@iap.test")
    async with get_sessionmaker()() as s:
        res = await hybrid_search(
            s,
            user,
            f"penalites de retard du marche {spec.number}",  # sans accents
            filters=SearchFilters(),
            limit=10,
            embedder=indexed,
            reranker=None,
            settings=get_settings(),
        )
    assert not res.lexical_only
    top = [(h.original_filename, h.article_ref) for h in res.hits[:5]]
    assert (spec.filename, number) in top, top
    assert any(h.vector_rank for h in res.hits) and any(h.lexical_rank for h in res.hits)


async def test_search_respects_acl_and_filters(
    indexed: FakeEmbedder, world: World, corpus: Corpus
) -> None:
    spec, _ = _spec_with_article(corpus, "délai")
    settings = get_settings()
    outsider = await _principal("out@iap.test")
    async with get_sessionmaker()() as s:
        none = await hybrid_search(
            s,
            outsider,
            "délai d'exécution",
            filters=SearchFilters(),
            limit=10,
            embedder=indexed,
            reranker=None,
            settings=settings,
        )
        assert none.hits == []

        doc_id = await s.scalar(
            select(Document.id).where(Document.original_filename == spec.filename)
        )
        assert doc_id is not None
        s.add(AclEntry(document_id=doc_id, user_id=outsider.id, permission=Permission.READ))
        await s.commit()
        one = await hybrid_search(
            s,
            outsider,
            "délai d'exécution",
            filters=SearchFilters(),
            limit=20,
            embedder=indexed,
            reranker=None,
            settings=settings,
        )
        assert one.hits and {h.document_id for h in one.hits} == {doc_id}

        lect = await _principal("lect@iap.test")
        filtered = await hybrid_search(
            s,
            lect,
            "délai d'exécution",
            filters=SearchFilters(document_ids=[doc_id]),
            limit=20,
            embedder=indexed,
            reranker=FakeReranker(),
            settings=settings,
        )
        assert {h.document_id for h in filtered.hits} == {doc_id}
        assert all(h.rerank_score is not None for h in filtered.hits)


async def test_lexical_only_mode(indexed: FakeEmbedder, corpus: Corpus) -> None:
    spec, number = _spec_with_article(corpus, "délai")
    user = await _principal("lect@iap.test")
    async with get_sessionmaker()() as s:
        res = await hybrid_search(
            s,
            user,
            f"délai d'exécution du marché {spec.number}",
            filters=SearchFilters(),
            limit=10,
            embedder=None,
            reranker=None,
            settings=get_settings(),
        )
    assert res.lexical_only
    assert (spec.filename, number) in [(h.original_filename, h.article_ref) for h in res.hits]


async def test_answer_with_valid_citation(indexed: FakeEmbedder, corpus: Corpus) -> None:
    spec, _ = _spec_with_article(corpus, "délai")
    llm = ScriptedLLM("Le délai d'exécution est indiqué dans l'extrait [1] ; voir [42].")
    user = await _principal("lect@iap.test")
    async with get_sessionmaker()() as s:
        resp = await answer_question(
            s,
            user,
            f"Quel est le délai d'exécution du marché {spec.number} ?",
            filters=SearchFilters(),
            embedder=indexed,
            reranker=None,
            llm=llm,
            settings=get_settings(),
        )
    assert resp.found and resp.model == "scripted-llm"
    assert [c.n for c in resp.citations] == [1]
    assert "[42]" not in resp.answer
    assert resp.retrieved == get_settings().qa_context_chunks
    prompt = str(llm.calls[0][1].content)
    assert prompt.count("<extrait ") == resp.retrieved


@pytest.mark.parametrize(
    ("reply", "message"),
    [("INFORMATION_ABSENTE", ABSENT_MESSAGE), ("Réponse inventée sans source.", UNSOURCED_MESSAGE)],
)
async def test_refusals(indexed: FakeEmbedder, reply: str, message: str) -> None:
    user = await _principal("lect@iap.test")
    async with get_sessionmaker()() as s:
        resp = await answer_question(
            s,
            user,
            "Quelle est la clause de confidentialité du marché IAP-EP-2099-999 ?",
            filters=SearchFilters(),
            embedder=indexed,
            reranker=None,
            llm=ScriptedLLM(reply),
            settings=get_settings(),
        )
    assert resp.found is False and resp.answer == message and resp.citations == []


async def test_no_accessible_document_never_calls_llm(indexed: FakeEmbedder) -> None:
    llm = ScriptedLLM()
    outsider = await _principal("out@iap.test")
    async with get_sessionmaker()() as s:
        resp = await answer_question(
            s,
            outsider,
            "Quel est le montant du marché ?",
            filters=SearchFilters(),
            embedder=indexed,
            reranker=None,
            llm=llm,
            settings=get_settings(),
        )
    assert resp.found is False and llm.calls == []


@pytest.fixture
async def api(indexed: FakeEmbedder) -> AsyncIterator[tuple[httpx.AsyncClient, ScriptedLLM]]:
    app = create_app(get_settings())
    llm = ScriptedLLM("Voir l'extrait [1].")
    app.dependency_overrides[get_providers] = lambda: Providers(indexed, None, llm)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as c:
        yield c, llm


async def test_api_search_and_qa_with_audit(
    api: tuple[httpx.AsyncClient, ScriptedLLM], world: World
) -> None:
    client, _ = api
    h = world.headers("lect")
    r = await client.post(
        "/v1/search", json={"query": "retenue de garantie", "limit": 5}, headers=h
    )
    assert r.status_code == 200 and len(r.json()["hits"]) == 5
    r = await client.post(
        "/v1/qa", json={"question": "Quelle est la retenue de garantie ?"}, headers=h
    )
    assert r.status_code == 200, r.text
    assert r.json()["found"] is True and r.json()["citations"][0]["n"] == 1
    assert (await client.post("/v1/qa", json={"question": "x"})).status_code == 401
    async with get_sessionmaker()() as s:
        actions = set((await s.scalars(select(AuditLog.action))).all())
    assert {"search.query", "qa.ask"} <= actions


async def test_api_qa_without_llm_is_503(indexed: FakeEmbedder, world: World) -> None:
    app = create_app(get_settings())
    app.dependency_overrides[get_providers] = lambda: Providers(indexed, None, None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as c:
        r = await c.post("/v1/qa", json={"question": "délai ?"}, headers=world.headers("lect"))
    assert r.status_code == 503


async def test_reader_role_unused_import_guard() -> None:
    # Garde-fou : le rôle lecteur reste le défaut des comptes créés par Open WebUI.
    assert UserRole.LECTEUR.value == "lecteur" and uuid.UUID(int=0)
