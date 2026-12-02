"""Appariement des postes de deux bordereaux (par code, puis par désignation)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from contract_rag.comparison.types import MatchKind, PriceLine
from contract_rag.comparison.units import fold_text

_STOPWORDS = frozenset(
    {"de", "du", "des", "la", "le", "les", "en", "a", "au", "aux", "et", "pour", "y", "compris"}
    | {"l", "d", "comprise", "comprises"}
)
_NUMERIC_PENALTY = 0.6
_TRAILING = ".-)(:;"

MatchResult = tuple[MatchKind, float | None, PriceLine | None, PriceLine | None]


@dataclass(frozen=True, slots=True)
class _Prepared:
    text: str
    words: frozenset[str]  # mots d'au moins 3 lettres
    numbers: frozenset[str]  # jetons contenant un chiffre (quantités, dosages, unités)


def _prepare(designation: str) -> _Prepared:
    tokens = [t for t in fold_text(designation).split() if t not in _STOPWORDS]
    return _Prepared(
        text=" ".join(tokens),
        words=frozenset(t for t in tokens if len(t) >= 3),
        numbers=frozenset(t for t in tokens if any(ch.isdigit() for ch in t)),
    )


def _jaccard(a: _Prepared, b: _Prepared) -> float:
    """Jaccard des mots, pondéré par leur longueur."""
    union = a.words | b.words
    if not union:
        return 0.0
    inter = a.words & b.words
    return sum(len(w) for w in inter) / sum(len(w) for w in union)


def _numeric_disagreement(a: _Prepared, b: _Prepared) -> bool:
    if not a.numbers or not b.numbers:
        return False
    return not (a.numbers <= b.numbers or b.numbers <= a.numbers)


def _score(a: _Prepared, b: _Prepared, floor: float = 0.0) -> float:
    """Score 0..1 ; renvoie 0.0 si une borne supérieure prouve qu'il serait < ``floor``."""
    if not a.text or not b.text:
        return 0.0
    jac = _jaccard(a, b)
    matcher = SequenceMatcher(None, a.text, b.text, autojunk=False)
    if (
        floor > 0
        and jac < floor
        and (matcher.real_quick_ratio() < floor or matcher.quick_ratio() < floor)
    ):
        return 0.0
    score = max(matcher.ratio(), jac)
    if _numeric_disagreement(a, b):
        score *= _NUMERIC_PENALTY
    return score


def similarity(a: str, b: str) -> float:
    """Similarité (0..1) de deux désignations.

    Désignations normalisées (minuscules, sans accents, ponctuation et mots vides retirés) ;
    score = max(ratio difflib, Jaccard pondéré des mots ≥ 3 lettres), multiplié par 0,6 si
    les nombres/unités des deux désignations sont en désaccord (350 ≠ 250).
    """
    return _score(_prepare(a), _prepare(b))


def normalize_code(code: str | None) -> str | None:
    """Code d'article normalisé : sans espaces ni ponctuation finale, zéros non significatifs
    retirés (« 01.2 » = « 1.2 »). ``None`` si vide.
    """
    if code is None:
        return None
    cleaned = re.sub(r"\s+", "", code.strip().lower()).rstrip(_TRAILING)
    cleaned = re.sub(r"\d+", lambda m: str(int(m.group())), cleaned)
    return cleaned or None


def match_lines(
    a: list[PriceLine],
    b: list[PriceLine],
    *,
    sure: float = 0.85,
    maybe: float = 0.65,
) -> list[MatchResult]:
    """Apparie les postes de A et de B.

    1. même code normalisé et désignations compatibles (similarité ≥ ``maybe``) → « code » ;
    2. puis appariement glouton par similarité décroissante : ≥ ``sure`` → « designation »,
       ≥ ``maybe`` → « uncertain » ; chaque poste n'est utilisé qu'une fois ;
    3. le reste → « only_a » / « only_b ».

    Ordre de sortie : postes de A dans l'ordre, puis les « only_b » dans l'ordre de B.
    """
    prep_a = [_prepare(line.designation) for line in a]
    prep_b = [_prepare(line.designation) for line in b]
    result_for_a: dict[int, MatchResult] = {}
    used_b: set[int] = set()

    by_code: dict[str, list[int]] = {}
    for j, line_b in enumerate(b):
        code_b = normalize_code(line_b.item_code)
        if code_b is not None:
            by_code.setdefault(code_b, []).append(j)

    for i, line_a in enumerate(a):
        code_a = normalize_code(line_a.item_code)
        if code_a is None:
            continue
        best: tuple[float, int] | None = None
        for j in by_code.get(code_a, []):
            if j in used_b:
                continue
            score = _score(prep_a[i], prep_b[j], maybe)
            if score >= maybe and (best is None or score > best[0]):
                best = (score, j)
        if best is not None:
            used_b.add(best[1])
            result_for_a[i] = ("code", None, line_a, b[best[1]])

    pairs: list[tuple[float, int, int]] = []
    for i in range(len(a)):
        if i in result_for_a:
            continue
        for j in range(len(b)):
            if j in used_b:
                continue
            score = _score(prep_a[i], prep_b[j], maybe)
            if score >= maybe:
                pairs.append((score, i, j))
    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    for score, i, j in pairs:
        if i in result_for_a or j in used_b:
            continue
        used_b.add(j)
        kind: MatchKind = "designation" if score >= sure else "uncertain"
        result_for_a[i] = (kind, score, a[i], b[j])

    out: list[MatchResult] = []
    for i, line_a in enumerate(a):
        out.append(result_for_a.get(i, ("only_a", None, line_a, None)))
    for j, line_b in enumerate(b):
        if j not in used_b:
            out.append(("only_b", None, None, line_b))
    return out
