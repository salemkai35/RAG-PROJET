"""Découpage d'un document analysé en chunks indexables (par article, avec contexte de section)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from contract_rag.parsing.structure import (
    format_article_heading,
    parse_article_heading,
    parse_section_heading,
    section_rank,
)
from contract_rag.parsing.types import Block, Chunk, ChunkType, ParsedDocument

CHARS_PER_TOKEN = 4
"""Estimation grossière : 1 token ≈ 4 caractères (adaptée au français, sans tokenizer)."""

PREAMBLE_LABEL = "Préambule"
"""Chemin de section du texte situé avant le premier article, hors de toute section."""

GENERIC_HEADING_RANK_OFFSET = 10
"""Rang des titres génériques (styles DOCX) : après les rangs PARTIE/TITRE/CHAPITRE/SECTION."""

_SENTENCE_END_RE = re.compile(r"(?<=[.!?;:])\s+")


def estimate_tokens(text: str) -> int:
    """Estime le nombre de tokens : ceil(len(text) / 4)."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


@dataclass(slots=True)
class _Item:
    kind: Literal["text", "table"]
    text: str
    page: int | None


@dataclass(slots=True)
class _Group:
    path: str
    header: str | None
    article_ref: str | None = None
    header_page: int | None = None
    has_title: bool = False
    article_level: int | None = None
    items: list[_Item] = field(default_factory=list)


def _hard_split(text: str, budget: int) -> list[str]:
    """Coupe en dur un texte sans fin de phrase exploitable (de préférence sur un espace)."""
    parts: list[str] = []
    remaining = text
    while len(remaining) > budget:
        cut = remaining.rfind(" ", int(budget * 0.6), budget + 1)
        if cut <= 0:
            cut = budget
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        parts.append(remaining)
    return parts


def _split_long(text: str, budget: int) -> list[str]:
    """Coupe un paragraphe trop long aux fins de phrase, puis en dur si nécessaire."""
    parts: list[str] = []
    current = ""
    for sentence in _SENTENCE_END_RE.split(text):
        if len(sentence) > budget:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_hard_split(sentence, budget))
        elif current and len(current) + 1 + len(sentence) > budget:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        parts.append(current)
    return parts


class _Chunker:
    def __init__(self, max_tokens: int, overlap_tokens: int) -> None:
        self.limit = max_tokens * CHARS_PER_TOKEN
        self.overlap_chars = overlap_tokens * CHARS_PER_TOKEN
        self.chunks: list[Chunk] = []

    def _add(
        self,
        group: _Group,
        content: str,
        chunk_type: ChunkType,
        pages: list[int | None],
    ) -> None:
        known = [p for p in pages if p is not None]
        self.chunks.append(
            Chunk(
                ordinal=len(self.chunks),
                content=content,
                section_path=group.path,
                article_ref=group.article_ref,
                chunk_type=chunk_type,
                page_start=min(known) if known else None,
                page_end=max(known) if known else None,
                token_estimate=estimate_tokens(content),
            )
        )

    def emit_group(self, group: _Group) -> None:
        header_page: list[int | None] = [group.header_page]  # consommé par le 1er chunk
        if not group.items:
            if group.article_ref is not None and group.has_title and group.header:
                self._add(group, group.header, "text", header_page)
            return
        run: list[_Item] = []
        for item in group.items:
            if item.kind == "text":
                run.append(item)
                continue
            self._emit_text(group, run, header_page)
            run = []
            self._emit_table(group, item, header_page)
        self._emit_text(group, run, header_page)

    @staticmethod
    def _take(header_page: list[int | None]) -> list[int | None]:
        taken = list(header_page)
        header_page.clear()
        return taken

    def _emit_text(self, group: _Group, run: list[_Item], header_page: list[int | None]) -> None:
        if not run:
            return
        header = group.header
        header_len = len(header) + 2 if header else 0
        budget = max(self.limit - header_len, self.limit // 2)
        pieces: list[tuple[str, int | None]] = []
        for item in run:
            if len(item.text) <= budget:
                pieces.append((item.text, item.page))
            else:
                pieces.extend((part, item.page) for part in _split_long(item.text, budget))

        def size(items: list[tuple[str, int | None]]) -> int:
            return header_len + sum(len(t) for t, _ in items) + 2 * max(0, len(items) - 1)

        def flush(items: list[tuple[str, int | None]]) -> None:
            body = "\n\n".join(t for t, _ in items)
            content = f"{header}\n\n{body}" if header else body
            pages = [p for _, p in items] + self._take(header_page)
            self._add(group, content, "text", pages)

        current: list[tuple[str, int | None]] = []
        for piece in pieces:
            if current and size([*current, piece]) > self.limit:
                flush(current)
                current = self._overlap(current, piece, size)
            current.append(piece)
        if current:
            flush(current)

    def _overlap(
        self,
        previous: list[tuple[str, int | None]],
        upcoming: tuple[str, int | None],
        size: Callable[[list[tuple[str, int | None]]], int],
    ) -> list[tuple[str, int | None]]:
        """Derniers paragraphes du chunk précédent, dans la limite du recouvrement et du budget."""
        kept: list[tuple[str, int | None]] = []
        total = 0
        for piece in reversed(previous):
            total += len(piece[0]) + 2
            if total > self.overlap_chars:
                break
            kept.insert(0, piece)
        while kept and size([*kept, upcoming]) > self.limit:
            kept.pop(0)
        return kept

    def _emit_table(self, group: _Group, item: _Item, header_page: list[int | None]) -> None:
        header = group.header
        header_len = len(header) + 2 if header else 0
        lines = item.text.split("\n")
        head: list[str] = []
        rows = lines
        if len(lines) >= 3 and set(lines[1].replace("|", "").replace(":", "").replace(" ", "")) <= {
            "-"
        }:
            head, rows = lines[:2], lines[2:]
        base = header_len + sum(len(h) + 1 for h in head)

        def flush(selected: list[str]) -> None:
            body = "\n".join([*head, *selected])
            content = f"{header}\n\n{body}" if header else body
            self._add(group, content, "table", [item.page, *self._take(header_page)])

        current: list[str] = []
        used = base
        for row in rows:
            if current and used + len(row) + 1 > self.limit:
                flush(current)
                current, used = [], base
            current.append(row)
            used += len(row) + 1
        if current or head:
            flush(current)


def _section_path(sections: dict[int, str]) -> list[str]:
    return [sections[rank] for rank in sorted(sections)]


def _plain_group(sections: dict[int, str]) -> _Group:
    labels = _section_path(sections)
    return _Group(
        path=" > ".join(labels) if labels else PREAMBLE_LABEL,
        header=labels[-1] if labels else None,
    )


def _set_section(sections: dict[int, str], rank: int, label: str) -> None:
    for existing in [r for r in sections if r >= rank]:
        del sections[existing]
    sections[rank] = label


def chunk_document(
    doc: ParsedDocument, *, max_tokens: int = 800, overlap_tokens: int = 80
) -> list[Chunk]:
    """Découpe un document en chunks par article, avec contexte de section.

    Un chunk de texte commence par la ligne d'en-tête de l'article (ou de la section) ; les
    longs articles sont coupés aux frontières de paragraphes avec recouvrement, les tableaux
    forment des chunks `table` distincts (en-tête Markdown répété si découpés).

    Raises:
        ValueError: paramètres de taille incohérents.
    """
    if max_tokens < 1 or overlap_tokens < 0 or overlap_tokens >= max_tokens:
        raise ValueError("Paramètres invalides : 0 <= overlap_tokens < max_tokens requis.")
    chunker = _Chunker(max_tokens, overlap_tokens)
    sections: dict[int, str] = {}
    group = _plain_group(sections)

    def start_article(number: str, title: str, block: Block) -> _Group:
        chunker.emit_group(group)
        header = format_article_heading(number, title)
        labels = [*_section_path(sections), header]
        return _Group(
            path=" > ".join(labels),
            header=header,
            article_ref=number,
            header_page=block.page_no,
            has_title=bool(title),
            article_level=block.level if block.kind == "heading" else None,
        )

    def start_section(rank: int, label: str) -> _Group:
        chunker.emit_group(group)
        _set_section(sections, rank, label)
        return _plain_group(sections)

    for block in doc.blocks:
        if block.kind == "table":
            group.items.append(_Item("table", block.text, block.page_no))
            continue
        text = block.text.strip()
        if not text:
            continue
        first, _, remainder = text.partition("\n")
        remainder = remainder.strip()
        article = parse_article_heading(first)
        section = parse_section_heading(first) if article is None else None
        if article is not None:
            group = start_article(article[0], article[1], block)
        elif section is not None:
            rank = section_rank(section)
            group = start_section(rank if rank is not None else 0, section)
        elif block.kind == "heading" and _closes_article(group, block):
            label = " ".join(text.split())
            group = start_section(GENERIC_HEADING_RANK_OFFSET + (block.level or 1), label)
            continue
        else:
            group.items.append(_Item("text", text, block.page_no))
            continue
        if remainder:
            group.items.append(_Item("text", remainder, block.page_no))
    chunker.emit_group(group)
    return chunker.chunks


def _closes_article(group: _Group, block: Block) -> bool:
    """Un titre générique devient une section sauf s'il est sous-titre de l'article courant."""
    if group.article_ref is None:
        return True
    if group.article_level is None:
        return False
    return (block.level or 1) <= group.article_level
