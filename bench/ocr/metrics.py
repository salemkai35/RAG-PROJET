"""Métriques du banc d'essai OCR : CER, WER et rappel des montants.

Les distances sont des distances de Levenshtein (insertion, suppression, substitution,
coût 1) calculées par l'algorithme bit-parallèle de Myers/Hyyrö sur des entiers Python :
temps O(n·⌈m/w⌉), mémoire O(min(n, m)).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Hashable, Sequence

_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u00b4": "'"})
_SPACES_RE = re.compile(r"\s+")  # \s couvre aussi l'espace insécable et fine insécable (Unicode)


def normalize(text: str) -> str:
    """Normalise espaces (réduits à un seul, bords retirés) et apostrophes typographiques.

    La casse n'est volontairement pas modifiée.
    """
    return _SPACES_RE.sub(" ", text.translate(_APOSTROPHES)).strip()


def levenshtein(a: Sequence[Hashable], b: Sequence[Hashable]) -> int:
    """Distance de Levenshtein entre deux séquences (caractères ou mots)."""
    if len(a) < len(b):
        a, b = b, a
    m = len(b)  # motif : la plus courte séquence
    if m == 0:
        return len(a)
    peq: dict[Hashable, int] = {}
    for i, item in enumerate(b):
        peq[item] = peq.get(item, 0) | (1 << i)
    mask = (1 << m) - 1
    high = 1 << (m - 1)
    pv, mv, score = mask, 0, m
    for item in a:
        eq = peq.get(item, 0)
        xv = eq | mv
        xh = ((((eq & pv) + pv) ^ pv) | eq) & mask
        ph = (mv | ~(xh | pv)) & mask
        mh = pv & xh
        if ph & high:
            score += 1
        elif mh & high:
            score -= 1
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = (mh | ~(xv | ph)) & mask
        mv = ph & xv
    return score


def _rate(distance: int, ref_len: int, hyp_len: int) -> float:
    if ref_len == 0:
        return 0.0 if hyp_len == 0 else 1.0
    return distance / ref_len


def cer(ref: str, hyp: str) -> float:
    """Taux d'erreur de caractères (après normalisation) ; peut dépasser 1."""
    r, h = normalize(ref), normalize(hyp)
    return _rate(levenshtein(r, h), len(r), len(h))


def wer(ref: str, hyp: str) -> float:
    """Taux d'erreur de mots (après normalisation) ; peut dépasser 1."""
    r, h = normalize(ref).split(), normalize(hyp).split()
    return _rate(levenshtein(r, h), len(r), len(h))


# Montant avec décimales : « 12 345 678,90 » (séparateurs de milliers : espace, espace
# insécable, espace fine insécable ou point), hors pourcentages (« 12,50 % »).
# Montant entier suivi d'une devise : « 500 000 DA ».
_GROUPED = r"\d{1,3}(?:[ \u00a0\u202f.]\d{3})+"
_AMOUNT_RE = re.compile(
    rf"(?<![\d,.])(?:(?P<i1>{_GROUPED}|\d+),(?P<d>\d{{2}})(?!\d)(?!\s*%)"
    rf"|(?P<i2>{_GROUPED}|\d+)(?=\s*(?:DA|DZD)\b))"
)


def amounts(text: str) -> list[str]:
    """Extrait les montants français et les renvoie normalisés (``"12345678.90"``).

    L'ordre d'apparition est conservé ; un montant entier suivi de ``DA``/``DZD`` reçoit
    ``.00``.
    """
    found: list[str] = []
    for m in _AMOUNT_RE.finditer(text):
        integer = m.group("i1") or m.group("i2")
        digits = re.sub(r"\D", "", integer)
        found.append(f"{int(digits)}.{m.group('d') or '00'}")
    return found


def amount_recall(ref: str, hyp: str) -> float | None:
    """Part des montants de ``ref`` retrouvés à l'identique dans ``hyp`` (multi-ensemble).

    Renvoie ``None`` si la référence ne contient aucun montant.
    """
    expected = Counter(amounts(ref))
    total = sum(expected.values())
    if total == 0:
        return None
    matched = sum((expected & Counter(amounts(hyp))).values())
    return matched / total
