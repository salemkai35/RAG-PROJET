"""Tests des métriques d'évaluation (données construites à la main)."""

from __future__ import annotations

import uuid

import pytest

from contract_rag.evaluation.dataset import EvalQuestion
from contract_rag.evaluation.metrics import (
    QuestionResult,
    citation_correct,
    normalize_value,
    percentile,
    reciprocal_rank,
    refusal_correct,
    retrieval_hit_at_k,
    summarize,
    value_correct,
)
from contract_rag.search.schemas import Citation, Hit, QAResponse


def _hit(filename: str, article: str | None) -> Hit:
    return Hit(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_title="t",
        original_filename=filename,
        ordinal=0,
        chunk_type="article",
        section_path="",
        article_ref=article,
        page_start=1,
        page_end=1,
        content="",
        lexical_rank=1,
        vector_rank=None,
        rrf_score=0.1,
        rerank_score=None,
    )


def _cit(filename: str, article: str | None) -> Citation:
    return Citation(
        n=1,
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_title="t",
        original_filename=filename,
        page_start=1,
        page_end=1,
        article_ref=article,
        section_path="",
    )


def _qa(found: bool, answer: str = "", cits: list[Citation] | None = None) -> QAResponse:
    return QAResponse(
        question="q", found=found, answer=answer, citations=cits or [], model=None, retrieved=3
    )


def _q(**kw: object) -> EvalQuestion:
    base: dict[str, object] = {
        "id": "q1",
        "question": "?",
        "answerable": True,
        "expected_filename": "a.pdf",
        "expected_articles": ["3"],
        "expected_values": [],
        "category": "x",
    }
    base.update(kw)
    return EvalQuestion.model_validate(base)


def test_normalize_value() -> None:
    assert normalize_value("12 345 678,90 DA") == "12345678.90da"
    assert normalize_value("12 345 678,90") in normalize_value("soit 12\u202f345\u00a0678,90 DA")
    assert normalize_value("Délai") == "delai"
    assert normalize_value("12345678.90") in normalize_value("12 345 678,90 DA")


def test_retrieval_hit_and_rr() -> None:
    q = _q()
    hits = [_hit("b.pdf", "3"), _hit("a.pdf", "5"), _hit("a.pdf", "Article 3")]
    assert not retrieval_hit_at_k(hits, q, 1)
    assert not retrieval_hit_at_k(hits, q, 2)
    assert retrieval_hit_at_k(hits, q, 3)
    assert reciprocal_rank(hits, q) == pytest.approx(1 / 3)
    assert reciprocal_rank([], q) == 0.0


def test_retrieval_without_expected_articles() -> None:
    q = _q(expected_articles=[])
    assert retrieval_hit_at_k([_hit("a.pdf", None)], q, 1)


def test_citation_correct() -> None:
    q = _q()
    assert citation_correct(_qa(True, "x", [_cit("a.pdf", "3")]), q)
    assert citation_correct(_qa(True, "x", [_cit("a.pdf", "3"), _cit("a.pdf", "9")]), q)
    assert not citation_correct(_qa(True, "x", [_cit("a.pdf", "3"), _cit("b.pdf", "3")]), q)
    assert not citation_correct(_qa(True, "x", [_cit("a.pdf", "4")]), q)
    assert not citation_correct(_qa(True, "x", []), q)
    assert not citation_correct(_qa(False, "x", [_cit("a.pdf", "3")]), q)


def test_value_correct() -> None:
    q = _q(expected_values=["12 345 678,90", "180"])
    assert value_correct(_qa(True, "Montant : 12 345 678,90 DA sous 180 jours"), q)
    assert not value_correct(_qa(True, "Montant : 12 345 678,90 DA"), q)


def test_refusal_correct() -> None:
    assert refusal_correct(_qa(False), _q(answerable=False, expected_filename=None))
    assert not refusal_correct(_qa(True), _q(answerable=False, expected_filename=None))
    assert refusal_correct(_qa(True), _q())
    assert not refusal_correct(_qa(False), _q())


def test_percentile() -> None:
    assert percentile([], 50) is None
    assert percentile([10.0, 20.0, 30.0, 40.0], 50) == 20.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == 40.0


def test_summarize() -> None:
    results = [
        QuestionResult(
            id="a",
            question="qa",
            answerable=True,
            has_expected_values=True,
            hit_at_1=True,
            hit_at_5=True,
            hit_at_10=True,
            reciprocal_rank=1.0,
            citation_ok=True,
            value_ok=True,
            refusal_ok=True,
            found=True,
            search_ms=10,
            answer_ms=100,
        ),
        QuestionResult(
            id="b",
            question="qb",
            answerable=True,
            hit_at_1=False,
            hit_at_5=False,
            hit_at_10=False,
            reciprocal_rank=0.0,
            citation_ok=False,
            refusal_ok=False,
            found=False,
            search_ms=30,
            answer_ms=300,
        ),
        QuestionResult(id="c", question="qc", answerable=False, refusal_ok=True, found=False),
        QuestionResult(id="d", question="qd", answerable=False, error="boom"),
    ]
    rep = summarize(results)
    assert (rep.n_questions, rep.n_answerable, rep.n_unanswerable) == (4, 2, 2)
    assert rep.recall_at_1 == 0.5 and rep.recall_at_10 == 0.5
    assert rep.mrr == 0.5
    assert rep.citation_accuracy == 0.5
    assert rep.value_accuracy == 1.0
    assert rep.refusal_accuracy == 1.0
    assert rep.false_refusal_rate == 0.5
    assert rep.search_p50_ms == 10 and rep.search_p95_ms == 30
    assert rep.n_errors == 1
    assert {f.id for f in rep.failures} == {"b", "d"}


def test_summarize_search_only() -> None:
    rep = summarize(
        [
            QuestionResult(
                id="a",
                question="q",
                answerable=True,
                hit_at_1=True,
                hit_at_5=True,
                hit_at_10=True,
                reciprocal_rank=1.0,
            )
        ]
    )
    assert rep.recall_at_10 == 1.0
    assert rep.citation_accuracy is None and not rep.answers_evaluated
