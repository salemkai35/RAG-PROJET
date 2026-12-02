"""Tests des utilitaires de tableaux (Markdown <-> lignes)."""

from __future__ import annotations

from contract_rag.parsing.tables import markdown_to_rows, rows_to_markdown


def test_rendu_markdown() -> None:
    md = rows_to_markdown([["A", "B"], ["1", "2"]])
    assert md == "| A | B |\n| --- | --- |\n| 1 | 2 |"


def test_lignes_vides_ignorees_et_largeur_completee() -> None:
    md = rows_to_markdown([["A", "B", "C"], ["", "", ""], ["1"]])
    assert md.split("\n") == ["| A | B | C |", "| --- | --- | --- |", "| 1 |  |  |"]


def test_tableau_vide() -> None:
    assert rows_to_markdown([["", " "], []]) == ""


def test_cellules_multilignes_aplaties() -> None:
    md = rows_to_markdown([["Désignation"], ["Béton\narmé\nB25"]])
    assert md.endswith("| Béton armé B25 |")


def test_aller_retour_avec_pipe_echappe() -> None:
    rows = [["Désignation", "Qté"], ["a | b", "1 234,50"], ["", "x"]]
    md = rows_to_markdown(rows)
    assert "a \\| b" in md
    assert markdown_to_rows(md) == rows


def test_separateur_ignore_mais_pas_une_ligne_de_donnees() -> None:
    rows = markdown_to_rows("| A | B |\n| --- | --- |\n| --- | y |")
    assert rows == [["A", "B"], ["---", "y"]]
