"""Métriques d'évaluation du RAG (fonctions pures)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence

from pydantic import BaseModel, Field

from contract_rag.evaluation.dataset import EvalQuestion
from contract_rag.search.schemas import Hit, QAResponse

_ARTICLE_NUMBER = re.compile(r"\d+(?:\.\d+)*")


def normalize_value(s: str) -> str:
    """Normalise une valeur pour comparaison.

    Minuscules, sans accents, espaces (dont insécables) supprimés, virgule décimale
    convertie en point : « 12 345 678,90 DA » et « 12345678.90 » deviennent comparables
    par inclusion.
    """
    decomposed = unicodedata.normalize("NFKD", s.lower())
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    compact = "".join(ch for ch in no_accents if not ch.isspace())
    return compact.replace(",", ".")


def _article_key(ref: str | None) -> str | None:
    """Clé comparable d'une référence d'article (« Article 12.3 » -> « 12.3 »)."""
    if ref is None:
        return None
    found = _ARTICLE_NUMBER.search(ref)
    return found.group(0) if found else ref.strip().lower()


def _article_matches(ref: str | None, expected: Sequence[str]) -> bool:
    key = _article_key(ref)
    return key is not None and key in {_article_key(e) for e in expected}


def retrieval_hit_at_k(hits: Sequence[Hit], q: EvalQuestion, k: int) -> bool:
    """Vrai si un des ``k`` premiers passages est le fichier (et l'article) attendu."""
    if q.expected_filename is None:
        return False
    for hit in hits[:k]:
        if hit.original_filename != q.expected_filename:
            continue
        if not q.expected_articles or _article_matches(hit.article_ref, q.expected_articles):
            return True
    return False


def reciprocal_rank(hits: Sequence[Hit], q: EvalQuestion) -> float:
    """Inverse du rang du premier bon passage (0 s'il est absent)."""
    for rank, hit in enumerate(hits, start=1):
        if retrieval_hit_at_k([hit], q, 1):
            return 1.0 / rank
    return 0.0


def citation_correct(resp: QAResponse, q: EvalQuestion) -> bool:
    """Réponse trouvée, citations toutes dans le bon fichier, au moins une dans un bon article."""
    if q.expected_filename is None or not resp.found or not resp.citations:
        return False
    if any(c.original_filename != q.expected_filename for c in resp.citations):
        return False
    if q.expected_articles:
        return any(_article_matches(c.article_ref, q.expected_articles) for c in resp.citations)
    return True


def value_correct(resp: QAResponse, q: EvalQuestion) -> bool:
    """Toutes les valeurs attendues (normalisées) figurent dans la réponse."""
    answer = normalize_value(resp.answer)
    return all(normalize_value(v) in answer for v in q.expected_values)


def refusal_correct(resp: QAResponse, q: EvalQuestion) -> bool:
    """Non répondable : ``found`` faux ; répondable : ``found`` vrai."""
    return resp.found is q.answerable


# --------------------------------------------------------------------------- #
# Résultats et rapport
# --------------------------------------------------------------------------- #
class QuestionResult(BaseModel):
    """Résultat brut d'une question (``None`` = métrique non évaluée)."""

    id: str
    question: str
    answerable: bool
    category: str = ""
    has_expected_values: bool = False
    hit_at_1: bool | None = None
    hit_at_5: bool | None = None
    hit_at_10: bool | None = None
    reciprocal_rank: float | None = None
    citation_ok: bool | None = None
    value_ok: bool | None = None
    refusal_ok: bool | None = None
    found: bool | None = None
    search_ms: float | None = None
    answer_ms: float | None = None
    error: str | None = None


class Failure(BaseModel):
    """Une question en échec et sa raison."""

    id: str
    question: str
    reason: str


class EvalReport(BaseModel):
    """Synthèse de l'évaluation (``None`` = non mesurable)."""

    n_questions: int
    n_answerable: int
    n_unanswerable: int
    answers_evaluated: bool
    recall_at_1: float | None = None
    recall_at_5: float | None = None
    recall_at_10: float | None = None
    mrr: float | None = None
    citation_accuracy: float | None = None
    value_accuracy: float | None = None
    refusal_accuracy: float | None = None
    false_refusal_rate: float | None = None
    search_p50_ms: float | None = None
    search_p95_ms: float | None = None
    answer_p50_ms: float | None = None
    answer_p95_ms: float | None = None
    n_errors: int = 0
    failures: list[Failure] = Field(default_factory=list)
    results: list[QuestionResult] = Field(default_factory=list)


def percentile(values: Sequence[float], p: float) -> float | None:
    """Percentile (méthode du rang le plus proche) ; ``None`` si aucune valeur."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _rate(flags: Sequence[bool | None]) -> float | None:
    known = [f for f in flags if f is not None]
    return sum(known) / len(known) if known else None


def _failure_reasons(r: QuestionResult) -> list[str]:
    if r.error:
        return [f"exception : {r.error}"]
    reasons: list[str] = []
    if r.answerable and r.hit_at_10 is False:
        reasons.append("recherche : passage attendu absent du top-10")
    if r.refusal_ok is False:
        reasons.append(
            "refus à tort" if r.answerable else "réponse donnée à une question sans réponse"
        )
    if r.answerable and r.citation_ok is False and r.refusal_ok is not False:
        reasons.append("citations incorrectes")
    if r.value_ok is False and r.refusal_ok is not False:
        reasons.append("valeur attendue absente de la réponse")
    return reasons


def summarize(results: Sequence[QuestionResult]) -> EvalReport:
    """Agrège les résultats par question en rapport."""
    answerable = [r for r in results if r.answerable]
    unanswerable = [r for r in results if not r.answerable]
    searched = [r for r in answerable if r.hit_at_10 is not None]
    answered_ans = [r for r in answerable if r.refusal_ok is not None]
    failures = [
        Failure(id=r.id, question=r.question, reason=" ; ".join(reasons))
        for r in results
        if (reasons := _failure_reasons(r))
    ]
    mrr_vals = [r.reciprocal_rank for r in searched if r.reciprocal_rank is not None]
    return EvalReport(
        n_questions=len(results),
        n_answerable=len(answerable),
        n_unanswerable=len(unanswerable),
        answers_evaluated=any(r.refusal_ok is not None for r in results),
        recall_at_1=_rate([r.hit_at_1 for r in searched]),
        recall_at_5=_rate([r.hit_at_5 for r in searched]),
        recall_at_10=_rate([r.hit_at_10 for r in searched]),
        mrr=sum(mrr_vals) / len(mrr_vals) if mrr_vals else None,
        citation_accuracy=_rate([r.citation_ok for r in answered_ans]),
        value_accuracy=_rate([r.value_ok for r in answered_ans if r.has_expected_values]),
        refusal_accuracy=_rate([r.refusal_ok for r in unanswerable]),
        false_refusal_rate=_rate([r.found is False for r in answered_ans if r.found is not None]),
        search_p50_ms=percentile([r.search_ms for r in results if r.search_ms is not None], 50),
        search_p95_ms=percentile([r.search_ms for r in results if r.search_ms is not None], 95),
        answer_p50_ms=percentile([r.answer_ms for r in results if r.answer_ms is not None], 50),
        answer_p95_ms=percentile([r.answer_ms for r in results if r.answer_ms is not None], 95),
        n_errors=sum(1 for r in results if r.error),
        failures=failures,
        results=list(results),
    )
