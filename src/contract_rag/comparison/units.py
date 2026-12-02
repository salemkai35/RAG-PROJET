"""Normalisation des unités de bordereau et conversion des durées en jours.

Calculs en ``Decimal`` uniquement. Rien n'est deviné : une unité inconnue est simplement
repliée (minuscules, sans accents ni points) pour permettre une comparaison stricte.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

_SPACES = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

_UNIT_ALIASES: dict[str, str] = {
    "m2": "m2",
    "metre carre": "m2",
    "metres carres": "m2",
    "m3": "m3",
    "metre cube": "m3",
    "metres cubes": "m3",
    "ml": "ml",
    "metre lineaire": "ml",
    "metres lineaires": "ml",
    "m": "m",
    "metre": "m",
    "metres": "m",
    "kg": "kg",
    "t": "t",
    "tonne": "t",
    "tonnes": "t",
    "u": "u",
    "unite": "u",
    "unites": "u",
    "pce": "u",
    "piece": "u",
    "pieces": "u",
    "nombre": "u",
    "nbre": "u",
    "ens": "ff",
    "ensemble": "ff",
    "ff": "ff",
    "forfait": "ff",
    "f": "ff",
    "l": "l",
    "litre": "l",
    "litres": "l",
    "h": "h",
    "heure": "h",
    "heures": "h",
    "j": "j",
    "jour": "j",
    "jours": "j",
}

# unité de durée -> (nombre de jours, exact ?)
_DURATION_UNITS: dict[str, tuple[Decimal, bool]] = {
    "j": (Decimal(1), True),
    "jour": (Decimal(1), True),
    "jours": (Decimal(1), True),
    "sem": (Decimal(7), True),
    "semaine": (Decimal(7), True),
    "semaines": (Decimal(7), True),
    "mois": (Decimal(30), False),
    "an": (Decimal(365), False),
    "ans": (Decimal(365), False),
    "annee": (Decimal(365), False),
    "annees": (Decimal(365), False),
}


def _strip_accents(text: str) -> str:
    """Minuscules sans accents ; la forme de compatibilité réduit « ² » en « 2 »."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def fold_text(text: str) -> str:
    """Replie un texte : minuscules, sans accents, ponctuation remplacée par des espaces."""
    return _NON_ALNUM.sub(" ", _strip_accents(text)).strip()


def normalize_unit(u: str | None) -> str | None:
    """Normalise une unité (« m² », « M.2 » → « m2 » ; « mètre linéaire » → « ml »).

    Une unité inconnue est renvoyée sous forme repliée ; ``None`` si vide.
    """
    if u is None:
        return None
    base = _SPACES.sub(" ", _strip_accents(u).replace(".", "")).strip()
    if not base:
        return None
    if base in _UNIT_ALIASES:
        return _UNIT_ALIASES[base]
    folded = fold_text(base)
    return _UNIT_ALIASES.get(folded, folded) or None


def duration_to_days(value: Decimal | None, unit: str | None) -> tuple[Decimal | None, bool]:
    """Convertit une durée en jours.

    Renvoie ``(jours, approximation)`` : 1 mois = 30 jours et 1 an = 365 jours sont des
    approximations (``True``) ; jours et semaines (7 jours) sont exacts. ``(None, False)``
    si la valeur ou l'unité est absente ou inconnue.
    """
    if value is None or unit is None:
        return None, False
    key = fold_text(unit.replace(".", ""))
    entry = _DURATION_UNITS.get(key)
    if entry is None:
        return None, False
    factor, exact = entry
    return value * factor, not exact
