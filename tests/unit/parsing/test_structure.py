"""Tests de la détection des titres d'articles et de sections."""

from __future__ import annotations

import pytest

from contract_rag.parsing.structure import (
    format_article_heading,
    parse_article_heading,
    parse_section_heading,
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("ARTICLE 12", ("12", "")),
        ("Article 12 :", ("12", "")),
        ("Art. 12.3 -", ("12.3", "")),
        ("ARTICLE PREMIER", ("1", "")),
        ("Article 1er", ("1", "")),
        ("Article premier - Objet", ("1", "Objet")),
        ("ARTICLE 4 – Délais", ("4", "Délais")),
        ("Article II", ("2", "")),
        ("Article XIV : Pénalités de retard", ("14", "Pénalités de retard")),
        ("Article 12.3. Garantie", ("12.3", "Garantie")),
        ("ARTICLE 7 PÉNALITÉS", ("7", "PÉNALITÉS")),
        ("  Article 5 - Prix", ("5", "Prix")),
    ],
)
def test_article_positif(line: str, expected: tuple[str, str]) -> None:
    assert parse_article_heading(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "conformément à l'article 12 du CCAG",
        "Le titulaire respecte l'Article 12 du CCAG.",
        "Article 12 du CCAG prévoit des pénalités.",
        "article 12 : minuscule",
        "Articles 12 et 13",
        "Article 12, alinéa 2",
        "Article",
        "Article CCAG",
        "Article 12 : " + "x" * 200,
        "Article 12\nsuite",
        "",
    ],
)
def test_article_faux_positif(line: str) -> None:
    assert parse_article_heading(line) is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("CHAPITRE II", "CHAPITRE II"),
        ("CHAPITRE II : Clauses financières", "CHAPITRE II - Clauses financières"),
        ("TITRE III", "TITRE III"),
        ("SECTION 2", "SECTION 2"),
        ("PARTIE 1 - Dispositions générales", "PARTIE 1 - Dispositions générales"),
        ("Chapitre premier", "CHAPITRE PREMIER"),
    ],
)
def test_section_positif(line: str, expected: str) -> None:
    assert parse_section_heading(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "Voir le chapitre II du présent contrat",
        "Le titre III prévoit que",
        "Section 2 du contrat s'applique",
        "SECTION",
        "CHAPITRE 2 : " + "y" * 200,
    ],
)
def test_section_faux_positif(line: str) -> None:
    assert parse_section_heading(line) is None


def test_format_article_heading() -> None:
    assert format_article_heading("12", "Pénalités") == "Article 12 - Pénalités"
    assert format_article_heading("12", "") == "Article 12"
