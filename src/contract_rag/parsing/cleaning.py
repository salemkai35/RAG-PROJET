"""Nettoyage du texte extrait : normalisation Unicode, césures, en-têtes/pieds de page."""

from __future__ import annotations

import math
import re
import unicodedata

from contract_rag.parsing.structure import parse_article_heading, parse_section_heading

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}
_LIGATURE_RE = re.compile("[" + "".join(_LIGATURES) + "]")
_INVISIBLE = {"\u00ad", "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}
_HYPHEN_BREAK_RE = re.compile(r"(\w)-[ \t]*\n[ \t]*(\w)")
_SPACES_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")

HEADER_FOOTER_WINDOW = 3
"""Nombre de lignes non vides examinées en haut et en bas de chaque page."""

HEADER_FOOTER_MIN_PAGES = 3
"""Nombre minimal de pages pour détecter des en-têtes/pieds de page répétés."""

HEADER_FOOTER_MIN_RATIO = 0.5
"""Part minimale de pages où une ligne doit apparaître pour être jugée répétée."""

_PAGE_NUMBER_RE = re.compile(
    r"^[-–—]?\s*(?:page\s+)?\d{1,4}(?:\s*(?:/|sur)\s*\d{1,4})?\s*[-–—]?$",
    re.IGNORECASE,
)


def _join_hyphenated(match: re.Match[str]) -> str:
    left, right = match.group(1), match.group(2)
    if left.islower() and right.islower():
        return left + right
    return match.group(0)


def normalize_text(s: str) -> str:
    """Normalise un texte extrait (NFC, ligatures, césures, espaces, lignes vides).

    La forme NFKC est volontairement évitée afin de conserver des caractères comme « m² ».
    """
    s = unicodedata.normalize("NFC", s)
    s = _LIGATURE_RE.sub(lambda m: _LIGATURES[m.group(0)], s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    chars: list[str] = []
    for ch in s:
        if ch in _INVISIBLE:
            continue
        if ch in "\n\t":
            chars.append(ch)
        elif unicodedata.category(ch) == "Cc":
            continue
        elif unicodedata.category(ch) == "Zs":
            chars.append(" ")
        else:
            chars.append(ch)
    s = "".join(chars)
    s = _HYPHEN_BREAK_RE.sub(_join_hyphenated, s)
    s = _SPACES_RE.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _BLANK_LINES_RE.sub("\n\n", s)
    return s.strip()


def _line_key(line: str) -> str:
    """Clé de comparaison d'une ligne : minuscules, chiffres neutralisés, espaces réduits."""
    text = unicodedata.normalize("NFC", line).casefold()
    text = re.sub(r"\d+", "0", text)
    return " ".join(text.split())


def _is_structural_heading(line: str) -> bool:
    return parse_article_heading(line) is not None or parse_section_heading(line) is not None


def _is_page_number(line: str) -> bool:
    return bool(_PAGE_NUMBER_RE.match(line.strip()))


def remove_repeated_lines(pages: list[str]) -> list[str]:
    """Supprime les en-têtes/pieds de page répétés et les lignes de numérotation de page.

    Une ligne est un en-tête/pied répété si, après neutralisation des chiffres, elle figure
    parmi les 3 premières ou 3 dernières lignes non vides d'au moins 50 % des pages
    (documents d'au moins 3 pages). Les lignes de simple numéro de page sont toujours retirées.
    """
    split: list[list[str]] = [
        [
            ln
            for ln in page.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if not _is_page_number(ln)
        ]
        for page in pages
    ]

    def candidates(lines: list[str]) -> list[int]:
        non_empty = [i for i, ln in enumerate(lines) if ln.strip()]
        picked = non_empty[:HEADER_FOOTER_WINDOW] + non_empty[-HEADER_FOOTER_WINDOW:]
        # Un titre d'article/section n'est jamais un en-tête (« Article 4 » ≡ « Article 5 »).
        return sorted(i for i in set(picked) if not _is_structural_heading(lines[i]))

    removable: set[str] = set()
    if len(pages) >= HEADER_FOOTER_MIN_PAGES:
        counts: dict[str, int] = {}
        for lines in split:
            for key in {_line_key(lines[i]) for i in candidates(lines)}:
                counts[key] = counts.get(key, 0) + 1
        minimum = math.ceil(len(pages) * HEADER_FOOTER_MIN_RATIO)
        removable = {key for key, n in counts.items() if n >= minimum}

    result: list[str] = []
    for lines in split:
        drop = {i for i in candidates(lines) if _line_key(lines[i]) in removable}
        result.append("\n".join(ln for i, ln in enumerate(lines) if i not in drop))
    return result
