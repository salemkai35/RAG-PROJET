"""Tests du banc d'essai OCR (métriques, génération de pages, moteur fake)."""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

import pytest

BENCH_DIR = Path(__file__).resolve().parents[2] / "bench" / "ocr"
sys.path.insert(0, str(BENCH_DIR))

import make_pages  # noqa: E402
import metrics  # noqa: E402
import run_bench  # noqa: E402


def _naive_levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def test_levenshtein_matches_naive() -> None:
    rng = random.Random(1)  # noqa: S311
    for _ in range(300):
        a = "".join(rng.choice("abc ") for _ in range(rng.randint(0, 40)))
        b = "".join(rng.choice("abc ") for _ in range(rng.randint(0, 40)))
        assert metrics.levenshtein(a, b) == _naive_levenshtein(a, b)
    assert metrics.levenshtein("kitten", "sitting") == 3
    assert metrics.levenshtein("x" * 200, "y" * 150) == 200  # au-delà de la taille d'un mot machine


def test_cer_wer() -> None:
    assert metrics.cer("abcd", "abcd") == 0.0
    assert metrics.cer("abcd", "abxd") == pytest.approx(0.25)
    assert metrics.cer("", "") == 0.0
    assert metrics.cer("", "a") == 1.0
    assert metrics.wer("le chat noir", "le chien noir") == pytest.approx(1 / 3)
    assert metrics.wer("a b c d", "a b") == pytest.approx(0.5)


def test_normalization_keeps_case() -> None:
    assert metrics.cer("L\u2019Entrepreneur  signe\n", "L'Entrepreneur signe") == 0.0
    assert metrics.cer("Abc", "abc") > 0


def test_amounts() -> None:
    text = (
        "Montant 12 345 678,90 DA, puis 1\u202f250,50 DA et 500 000 DA ; retenue de 12,50 % "
        "le 12/03/2024, article 5, soit 7,50 DA."
    )
    assert metrics.amounts(text) == ["12345678.90", "1250.50", "500000.00", "7.50"]


def test_amount_recall() -> None:
    ref = "Total 1 000,00 DA et 2 500,50 DA"
    assert metrics.amount_recall(ref, "1 000,00 DA 2 500,50") == 1.0
    assert metrics.amount_recall(ref, "1 000,00 DA 2 500,59") == 0.5
    assert metrics.amount_recall("aucun montant", "x") is None


def test_generate_pages_deterministic(tmp_path: Path) -> None:
    def digest(root: Path) -> dict[str, str]:
        return {
            p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    for name in ("a", "b"):
        make_pages.generate(tmp_path / name, 3, seed=7, render_dpi=100)
    assert digest(tmp_path / "a") == digest(tmp_path / "b")
    manifest = json.loads((tmp_path / "a" / "manifest.json").read_text(encoding="utf-8"))
    pages = manifest["pages"]
    assert [p["id"] for p in pages] == ["001", "002", "003"]
    assert [p["has_table"] for p in pages] == [False, False, True]
    assert [p["level"] for p in pages] == ["clean", "light", "medium"]
    for p in pages:
        truth = (tmp_path / "a" / p["ground_truth"]).read_text(encoding="utf-8")
        assert (tmp_path / "a" / p["image"]).stat().st_size > 0
        assert p["expected_amounts"] == metrics.amounts(truth)
        assert "Article" in truth
    assert "Total HT" in (tmp_path / "a" / "ground_truth" / "003.txt").read_text(encoding="utf-8")
    other = tmp_path / "c"
    make_pages.generate(other, 1, seed=8, render_dpi=100)
    assert digest(other)["ground_truth/001.txt"] != digest(tmp_path / "a")["ground_truth/001.txt"]


def test_run_bench_fake(tmp_path: Path) -> None:
    data = tmp_path / "data"
    results = tmp_path / "results"
    make_pages.generate(data, 3, seed=3, render_dpi=100)
    code = run_bench.main(["--pages", str(data), "--engine", "fake", "--results-dir", str(results)])
    assert code == 0
    doc = json.loads((results / "fake.json").read_text(encoding="utf-8"))
    assert doc["engine"] == "fake"
    assert len(doc["pages"]) == 3
    assert 0 < doc["overall"]["cer_mean"] < 0.15
    assert set(doc["by_level"]) == {"clean", "light", "medium"}
    assert set(doc["by_table"]) == {"avec_tableau", "sans_tableau"}
    report = (results / "report.md").read_text(encoding="utf-8")
    assert "| fake |" in report
    assert "à renseigner" in report
    assert "Montants exacts" in report


def test_percentile_and_report_multiple(tmp_path: Path) -> None:
    assert run_bench.percentile([], 0.9) is None
    assert run_bench.percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.9) == pytest.approx(4.6)
    pages = [
        {"id": "001", "level": "clean", "has_table": False, "cer": 0.01, "wer": 0.02,
         "amount_recall": 1.0, "n_amounts": 2, "n_amounts_found": 2, "duration_s": 1.0,
         "error": None},
    ]  # fmt: skip
    for name in ("m1", "m2"):
        doc = run_bench.build_result(name, pages, {})
        (tmp_path / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    report = run_bench.build_report(tmp_path)
    assert "| m1 |" in report and "| m2 |" in report
