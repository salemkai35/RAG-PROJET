"""Exécution de l'évaluation sur une base indexée et rendu du rapport."""

from __future__ import annotations

import time

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from contract_rag.ai.base import EmbeddingProvider, LLMProvider, RerankProvider
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings
from contract_rag.evaluation import metrics
from contract_rag.evaluation.dataset import EvalDataset, EvalQuestion
from contract_rag.evaluation.metrics import EvalReport, QuestionResult
from contract_rag.search.schemas import QAResponse, SearchFilters, SearchResponse

# Cibles du lot 3.
TARGET_RECALL_AT_10 = 0.85
TARGET_CITATIONS = 0.90
TARGET_REFUSAL = 0.90


def _ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000.0


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


async def _evaluate_search(
    sessionmaker: async_sessionmaker[AsyncSession],
    user: CurrentUser,
    q: EvalQuestion,
    result: QuestionResult,
    *,
    embedder: EmbeddingProvider | None,
    reranker: RerankProvider | None,
    settings: Settings,
    k: int,
) -> None:
    from contract_rag.search.hybrid import hybrid_search

    start = time.perf_counter()
    async with sessionmaker() as session:
        resp: SearchResponse = await hybrid_search(
            session,
            user,
            q.question,
            filters=SearchFilters(),
            limit=k,
            embedder=embedder,
            reranker=reranker,
            settings=settings,
        )
    result.search_ms = _ms(start)
    result.hit_at_1 = metrics.retrieval_hit_at_k(resp.hits, q, 1)
    result.hit_at_5 = metrics.retrieval_hit_at_k(resp.hits, q, 5)
    result.hit_at_10 = metrics.retrieval_hit_at_k(resp.hits, q, 10)
    result.reciprocal_rank = metrics.reciprocal_rank(resp.hits, q)


async def _evaluate_answer(
    sessionmaker: async_sessionmaker[AsyncSession],
    user: CurrentUser,
    q: EvalQuestion,
    result: QuestionResult,
    *,
    embedder: EmbeddingProvider | None,
    reranker: RerankProvider | None,
    llm: LLMProvider,
    settings: Settings,
) -> None:
    from contract_rag.qa.answer import answer_question

    start = time.perf_counter()
    async with sessionmaker() as session:
        resp: QAResponse = await answer_question(
            session,
            user,
            q.question,
            filters=SearchFilters(),
            embedder=embedder,
            reranker=reranker,
            llm=llm,
            settings=settings,
        )
    result.answer_ms = _ms(start)
    result.found = resp.found
    result.refusal_ok = metrics.refusal_correct(resp, q)
    if q.answerable:
        result.citation_ok = metrics.citation_correct(resp, q)
        if q.expected_values:
            result.value_ok = metrics.value_correct(resp, q)


async def run_eval(
    sessionmaker: async_sessionmaker[AsyncSession],
    user: CurrentUser,
    dataset: EvalDataset,
    *,
    embedder: EmbeddingProvider | None,
    reranker: RerankProvider | None,
    llm: LLMProvider | None,
    settings: Settings,
    k: int = 10,
) -> EvalReport:
    """Évalue la recherche (questions répondables) puis, si ``llm`` est fourni, les réponses.

    Une exception sur une question est consignée (échec) sans interrompre l'évaluation.
    """
    results: list[QuestionResult] = []
    for q in dataset.questions:
        result = QuestionResult(
            id=q.id,
            question=q.question,
            answerable=q.answerable,
            category=q.category,
            has_expected_values=bool(q.expected_values),
        )
        errors: list[str] = []
        if q.answerable:
            try:
                await _evaluate_search(
                    sessionmaker,
                    user,
                    q,
                    result,
                    embedder=embedder,
                    reranker=reranker,
                    settings=settings,
                    k=k,
                )
            except Exception as exc:  # noqa: BLE001 - on continue l'évaluation
                errors.append(f"recherche {_describe(exc)}")
        if llm is not None:
            try:
                await _evaluate_answer(
                    sessionmaker,
                    user,
                    q,
                    result,
                    embedder=embedder,
                    reranker=reranker,
                    llm=llm,
                    settings=settings,
                )
            except Exception as exc:  # noqa: BLE001 - on continue l'évaluation
                errors.append(f"réponse {_describe(exc)}")
        if errors:
            result.error = " | ".join(errors)
        results.append(result)
    return metrics.summarize(results)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _ms_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f} ms"


def _status(value: float | None, target: float) -> str:
    if value is None:
        return "n/a"
    return "✅" if value >= target else "❌"


def render_markdown(report: EvalReport) -> str:
    """Rapport Markdown : tableau des métriques (cibles du lot 3) et liste des échecs."""
    lines = [
        "# Évaluation du RAG",
        "",
        f"Questions : {report.n_questions} "
        f"({report.n_answerable} répondables, {report.n_unanswerable} non répondables) ; "
        f"erreurs : {report.n_errors}.",
        "",
        "| Métrique | Valeur | Cible | |",
        "|---|---|---|---|",
        f"| Recall@1 | {_pct(report.recall_at_1)} | | |",
        f"| Recall@5 | {_pct(report.recall_at_5)} | | |",
        f"| Recall@10 | {_pct(report.recall_at_10)} | ≥ {TARGET_RECALL_AT_10:.0%} | "
        f"{_status(report.recall_at_10, TARGET_RECALL_AT_10)} |",
        f"| MRR | {_num(report.mrr)} | | |",
        f"| Citations correctes | {_pct(report.citation_accuracy)} | ≥ {TARGET_CITATIONS:.0%} | "
        f"{_status(report.citation_accuracy, TARGET_CITATIONS)} |",
        f"| Valeurs correctes | {_pct(report.value_accuracy)} | | |",
        f"| Refus correct (non répondables) | {_pct(report.refusal_accuracy)} | "
        f"≥ {TARGET_REFUSAL:.0%} | {_status(report.refusal_accuracy, TARGET_REFUSAL)} |",
        f"| Faux refus (répondables) | {_pct(report.false_refusal_rate)} | | |",
        f"| Latence recherche p50 / p95 | {_ms_text(report.search_p50_ms)} / "
        f"{_ms_text(report.search_p95_ms)} | | |",
        f"| Latence réponse p50 / p95 | {_ms_text(report.answer_p50_ms)} / "
        f"{_ms_text(report.answer_p95_ms)} | | |",
    ]
    if not report.answers_evaluated:
        lines += ["", "_Réponses non évaluées (exécuter avec `--llm`)._"]
    if report.failures:
        lines += ["", f"## Échecs ({len(report.failures)})", ""]
        lines += [f"- `{f.id}` {f.question} — {f.reason}" for f in report.failures]
    return "\n".join(lines) + "\n"
