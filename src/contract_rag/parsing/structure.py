"""Détection des titres d'articles et de sections dans les contrats français."""

from __future__ import annotations

import re

MAX_HEADING_LENGTH = 150
"""Longueur maximale (caractères) d'une ligne pour qu'elle puisse être un titre."""

_ARTICLE_RE = re.compile(
    r"""^
    (?P<kw>(?:ARTICLE|Article)\s+|(?:ART|Art)(?:\.\s*|\s+))
    (?P<num>(?i:premi[eè]re?)|\d+(?:\.\d+)*(?:er|ère)?|[IVXLC]+)
    (?![\w])
    \s*(?P<sep>[:.\-–—]*)\s*
    (?P<rest>.*)$""",
    re.VERBOSE,
)

_SECTION_RE = re.compile(
    r"""^
    (?P<kw>CHAPITRE|Chapitre|TITRE|Titre|SECTION|Section|PARTIE|Partie)\s+
    (?P<num>(?i:premi[eè]re?)|\d+|[IVXLC]+)
    (?![\w])
    \s*(?P<sep>[:.\-–—]*)\s*
    (?P<rest>.*)$""",
    re.VERBOSE,
)

_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}

SECTION_RANKS = {"PARTIE": 0, "TITRE": 1, "CHAPITRE": 2, "SECTION": 3}
"""Hiérarchie des titres de niveau supérieur (0 = le plus haut)."""

ARTICLE_LEVEL = 5
"""Niveau de titre des articles (sections : 1 à 4)."""


def _roman_to_int(value: str) -> int | None:
    total = 0
    previous = 0
    for ch in reversed(value):
        current = _ROMAN_VALUES[ch]
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    return total if total > 0 else None


def _normalize_number(raw: str, *, allow_dotted: bool) -> str | None:
    lowered = raw.lower()
    if lowered.startswith("premi"):
        return "1"
    if raw[0].isdigit():
        digits = re.sub(r"(?:er|ère)$", "", raw)
        parts = digits.split(".")
        if len(parts) > 1 and not allow_dotted:
            return None
        return ".".join(str(int(p)) for p in parts)
    value = _roman_to_int(raw)
    return str(value) if value is not None else None


def _accept_trailer(kw: str, sep: str, rest: str) -> bool:
    """Écarte les débuts de phrase (« Article 12 du CCAG prévoit… »)."""
    if sep or not rest:
        return True
    if not kw.strip(" .").isupper():
        return False
    return rest[0].isupper() or rest[0].isdigit()


def parse_article_heading(line: str) -> tuple[str, str] | None:
    """Reconnaît un titre d'article ; renvoie (numéro normalisé, titre éventuellement vide).

    Exemples : « Article 12 : Pénalités » → ("12", "Pénalités"), « ARTICLE PREMIER » → ("1", ""),
    « Article II » → ("2", ""). Une mention en milieu de phrase n'est pas un titre.
    """
    text = line.lstrip()
    if "\n" in text or len(text) > MAX_HEADING_LENGTH:
        return None
    match = _ARTICLE_RE.match(text.rstrip())
    if match is None:
        return None
    rest = match.group("rest").strip()
    if not _accept_trailer(match.group("kw"), match.group("sep"), rest):
        return None
    number = _normalize_number(match.group("num"), allow_dotted=True)
    if number is None:
        return None
    return number, rest


def parse_section_heading(line: str) -> str | None:
    """Reconnaît un titre de niveau supérieur (CHAPITRE, TITRE, SECTION, PARTIE).

    Renvoie le libellé normalisé, par ex. « CHAPITRE II - Clauses financières ».
    """
    text = line.lstrip()
    if "\n" in text or len(text) > MAX_HEADING_LENGTH:
        return None
    match = _SECTION_RE.match(text.rstrip())
    if match is None:
        return None
    rest = match.group("rest").strip()
    if not _accept_trailer(match.group("kw"), match.group("sep"), rest):
        return None
    keyword = match.group("kw").upper()
    raw_num = match.group("num")
    number = "PREMIER" if raw_num.lower().startswith("premi") else raw_num.upper()
    label = f"{keyword} {number}"
    return f"{label} - {rest}" if rest else label


def section_rank(label: str) -> int | None:
    """Rang hiérarchique d'un libellé produit par `parse_section_heading` (0 = le plus haut)."""
    return SECTION_RANKS.get(label.split(" ", 1)[0].upper())


def format_article_heading(number: str, title: str) -> str:
    """Ligne d'en-tête normalisée d'un article : « Article 12 - Pénalités »."""
    return f"Article {number} - {title}" if title else f"Article {number}"


def heading_level(line: str) -> int | None:
    """Niveau de titre d'une ligne (sections 1..4, articles 5), None si ce n'est pas un titre."""
    section = parse_section_heading(line)
    if section is not None:
        rank = section_rank(section)
        return (rank if rank is not None else 0) + 1
    if parse_article_heading(line) is not None:
        return ARTICLE_LEVEL
    return None
