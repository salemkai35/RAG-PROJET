"""Types partagés du parsing et du découpage (contrat entre parsing, ingestion et recherche)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

DocumentFormat = Literal["pdf", "docx", "xlsx"]
BlockKind = Literal["heading", "paragraph", "table"]
ChunkType = Literal["text", "table"]


class ParsingError(Exception):
    """Document illisible ou corrompu."""


class UnsupportedFormat(ParsingError):
    """Format non pris en charge (ou pas encore : XLSX au lot 4)."""


@dataclass(frozen=True, slots=True)
class PageInfo:
    """Diagnostic d'une page PDF (numérotation à partir de 1)."""

    page_no: int
    text: str  # texte natif nettoyé (vide si page scannée)
    char_count: int  # caractères non blancs du texte natif brut
    image_coverage: float  # part de la surface couverte par des images, 0..1
    needs_ocr: bool  # page considérée comme scannée → OCR au lot 4


@dataclass(frozen=True, slots=True)
class Block:
    """Unité logique dans l'ordre de lecture."""

    kind: BlockKind
    text: str  # tableau : Markdown
    page_no: int | None  # None pour DOCX (pas de pagination fiable)
    level: int | None = None  # niveau de titre (1 = plus haut), None sinon


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    format: DocumentFormat
    blocks: list[Block]
    page_count: int | None = None  # PDF uniquement
    pages: list[PageInfo] = field(default_factory=list)  # PDF uniquement

    @property
    def pages_needing_ocr(self) -> list[int]:
        return [p.page_no for p in self.pages if p.needs_ocr]


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int  # ordre dans le document, à partir de 0
    content: str  # texte indexé (commence par le titre de l'article/section)
    section_path: str  # ex. "CHAPITRE II > Article 12 - Pénalités" ("" si aucun)
    article_ref: str | None  # numéro normalisé : "12", "12.3", "1" (pour « premier »)
    chunk_type: ChunkType
    page_start: int | None
    page_end: int | None
    token_estimate: int
