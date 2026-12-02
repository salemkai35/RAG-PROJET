"""Normalisation du texte pour la recherche plein texte (indépendante de l'extension unaccent)."""

from __future__ import annotations

import unicodedata

_LIGATURES = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})


def fold(text: str) -> str:
    """Retire les accents (« pénalité » → « penalite ») ; la casse est gérée par PostgreSQL."""
    decomposed = unicodedata.normalize("NFD", text.translate(_LIGATURES))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def chunk_search_meta(document_title: str) -> str:
    """Métadonnées indexées avec le poids le plus fort (titre, n° de marché)."""
    return fold(document_title)


def chunk_search_text(section_path: str, content: str) -> str:
    """Texte du passage indexé (poids faible), précédé de sa section."""
    return fold(f"{section_path}\n{content}")


def chunk_embedding_text(document_title: str, section_path: str, content: str) -> str:
    return f"Document : {document_title}\nSection : {section_path}\n\n{content}"
