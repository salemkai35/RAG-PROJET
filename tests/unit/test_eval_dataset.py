"""Tests du jeu de questions d'évaluation."""

from __future__ import annotations

from pathlib import Path

import pytest

from contract_rag.evaluation.dataset import EvalDataset, load_dataset, save_dataset
from tests.eval.build_dataset import build_dataset
from tests.fixtures.fake_contracts import ContractSpec, generate_corpus


@pytest.fixture(scope="module")
def specs(tmp_path_factory: pytest.TempPathFactory) -> list[ContractSpec]:
    return generate_corpus(tmp_path_factory.mktemp("eval_corpus"), n=20, seed=42)


@pytest.fixture(scope="module")
def dataset(specs: list[ContractSpec]) -> EvalDataset:
    return build_dataset(specs)


def test_size_and_unanswerable(dataset: EvalDataset) -> None:
    assert 50 <= len(dataset.questions) <= 75
    assert sum(1 for q in dataset.questions if not q.answerable) >= 12


def test_ids_unique(dataset: EvalDataset) -> None:
    ids = [q.id for q in dataset.questions]
    assert len(ids) == len(set(ids))


def test_deterministic(specs: list[ContractSpec], dataset: EvalDataset) -> None:
    assert build_dataset(specs) == dataset


def test_answerable_refer_to_existing_files_and_articles(
    specs: list[ContractSpec], dataset: EvalDataset
) -> None:
    by_name = {s.filename: s for s in specs if s.duplicate_of is None}
    for q in dataset.questions:
        if not q.answerable:
            assert q.expected_filename is None and not q.expected_articles
            continue
        assert q.expected_filename in by_name, q
        spec = by_name[q.expected_filename]
        numbers = {a.number for a in spec.articles}
        assert q.expected_articles, q
        assert set(q.expected_articles) <= numbers, q
        assert not set(q.expected_articles) & set(spec.scanned_article_numbers), q
        assert spec.number in q.question, q
        assert all(v.strip() for v in q.expected_values)


def test_roundtrip(dataset: EvalDataset, tmp_path: Path) -> None:
    path = tmp_path / "ds.json"
    save_dataset(dataset, path)
    assert load_dataset(path) == dataset
