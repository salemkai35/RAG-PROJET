"""Jeu de questions d'évaluation (format JSON UTF-8)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field


class EvalQuestion(BaseModel):
    """Une question et sa vérité terrain.

    Une question non répondable (``answerable = False``) n'a ni fichier ni article attendus :
    le système doit refuser de répondre (``found = False``).
    """

    id: str
    question: str
    answerable: bool
    expected_filename: str | None = None
    expected_articles: list[str] = Field(default_factory=list)
    expected_values: list[str] = Field(default_factory=list)
    category: str = ""


class EvalDataset(BaseModel):
    """Ensemble versionné de questions."""

    version: str
    questions: list[EvalQuestion] = Field(default_factory=list)


def load_dataset(path: Path) -> EvalDataset:
    """Charge un jeu de questions depuis un fichier JSON UTF-8."""
    return EvalDataset.model_validate_json(path.read_text(encoding="utf-8"))


def save_dataset(ds: EvalDataset, path: Path) -> None:
    """Écrit le jeu de questions en JSON UTF-8 (accents conservés)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ds.model_dump_json(indent=2) + "\n", encoding="utf-8")
