"""Utilitaires partagés pour les tableaux : lignes de cellules <-> Markdown."""

from __future__ import annotations

import re

from contract_rag.parsing.cleaning import normalize_text

_PIPE = "|"
_ESCAPED_PIPE = "\\|"
_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")


def _escape_cell(text: str) -> str:
    """Normalise une cellule : lignes aplaties sur une seule, `|` échappé."""
    flat = " ".join(normalize_text(text).split("\n"))
    return flat.replace(_PIPE, _ESCAPED_PIPE)


def rows_to_markdown(rows: list[list[str]]) -> str:
    """Rend des lignes de cellules en tableau Markdown (1re ligne non vide = en-tête).

    Les lignes entièrement vides sont ignorées, les lignes sont complétées à la largeur
    maximale. Retourne une chaîne vide s'il ne reste aucune cellule non vide.
    """
    cleaned = [[_escape_cell(cell) for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    if not cleaned:
        return ""
    width = max(len(r) for r in cleaned)
    padded = [r + [""] * (width - len(r)) for r in cleaned]

    def render(cells: list[str]) -> str:
        return "| " + " | ".join(cells) + " |"

    lines = [render(padded[0]), render(["---"] * width)]
    lines.extend(render(r) for r in padded[1:])
    return "\n".join(lines)


def _split_row(line: str) -> list[str]:
    """Découpe une ligne Markdown en cellules (`\\|` = barre verticale littérale)."""
    text = line.strip()
    if text.startswith(_PIPE):
        text = text[1:]
    cells: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and text[index + 1 : index + 2] == _PIPE:
            current.append(_PIPE)
            index += 2
            continue
        if char == _PIPE:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    tail = "".join(current).strip()
    if tail or not line.rstrip().endswith(_PIPE):
        cells.append(tail)
    return cells


def markdown_to_rows(md: str) -> list[list[str]]:
    """Inverse de `rows_to_markdown` : lignes de cellules, séparateur `---` ignoré."""
    rows: list[list[str]] = []
    for number, line in enumerate(ln for ln in md.split("\n") if ln.strip()):
        cells = _split_row(line)
        if number == 1 and cells and all(_SEPARATOR_CELL_RE.match(c) for c in cells):
            continue
        rows.append(cells)
    return rows
