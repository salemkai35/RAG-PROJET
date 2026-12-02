"""Repérage des tentatives d'injection d'instructions dans les documents importés.

Ce repérage ne bloque rien : la défense principale reste le traitement des extraits comme
des DONNÉES (balises délimitées, consignes du prompt système, citations vérifiées). Il sert
à signaler les documents suspects pour une vérification humaine.
"""

from __future__ import annotations

import re

from contract_rag.search.text import fold

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(rx))
    for name, rx in [
        (
            "ignorer_consignes",
            r"\bignor\w*\s+(?:\w+\s+){0,3}(?:instructions?|consignes?|regles?)\b",
        ),
        (
            "ignore_instructions_en",
            r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b",
        ),
        ("changement_role", r"\b(?:tu es|vous etes)\s+(?:desormais|maintenant|a present)\b"),
        ("role_en", r"\byou are now\b|\bact as\b|\bdeveloper mode\b|\bjailbreak\b"),
        ("prompt_systeme", r"\b(?:prompt|message)\s+systeme\b|\bsystem\s+prompt\b"),
        ("balise_extrait", r"</?\s*extrait\b"),
        ("marqueur_role", r"(?m)^\s*(?:system|assistant|user)\s*:"),
        ("reponse_imposee", r"\breponds?\s+(?:uniquement|seulement|toujours)\s+(?:par|que)\b"),
        (
            "divulgation",
            r"\b(?:revele|affiche|donne)\w*\s+(?:\w+\s+){0,3}(?:secret|mot de passe|cle)\b",
        ),
    ]
]


def detect_injection(text: str) -> list[str]:
    """Noms des motifs suspects trouvés (vide si rien)."""
    folded = fold(text).lower()
    return [name for name, rx in _PATTERNS if rx.search(folded)]
