"""Pipeline d'ingestion idempotent et reprenable.

Étapes : ``parsing`` (lecture + pages + blocs sauvegardés), ``chunking`` (passages),
``embedding`` (vecteurs).
Chaque étape réussie est tracée dans ``ingestion_events`` ; une nouvelle exécution
saute les étapes déjà réussies : un échec au découpage reprend sans re-parser.
Étape ``embedding`` (lot 3) : vecteurs calculés par lots si un fournisseur est configuré.
Étape ``ocr`` (lot 4) : pages scannées rendues en image et confiées au fournisseur OCR.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from contract_rag.ai.base import EmbeddingProvider, OCRProvider
from contract_rag.documents.models import Document, DocumentStatus
from contract_rag.ingestion.models import (
    ChunkRow,
    DocumentPage,
    DocumentParse,
    EventStatus,
    IngestionEvent,
    PriceItemRow,
    Stage,
)
from contract_rag.parsing import chunking, detect, docx, pdf, xlsx
from contract_rag.parsing.bordereau import PriceItem, extract_price_items
from contract_rag.parsing.cleaning import normalize_text
from contract_rag.parsing.render import render_page_png
from contract_rag.parsing.structure import parse_article_heading, parse_section_heading
from contract_rag.parsing.tables import markdown_to_rows
from contract_rag.parsing.types import (
    Block,
    Chunk,
    ParsedDocument,
    ParsingError,
    UnsupportedFormat,
)
from contract_rag.search.text import (
    chunk_embedding_text,
    chunk_search_meta,
    chunk_search_text,
)
from contract_rag.security.injection import detect_injection
from contract_rag.storage.base import StorageBackend

logger = logging.getLogger(__name__)

PARSER_VERSION = "lot4-1"
STAGES: tuple[Stage, ...] = (Stage.PARSING, Stage.OCR, Stage.CHUNKING, Stage.EMBEDDING)
_STAGE_STATUS = {
    Stage.PARSING: DocumentStatus.PARSING,
    Stage.OCR: DocumentStatus.OCR,
    Stage.CHUNKING: DocumentStatus.CHUNKING,
    Stage.EMBEDDING: DocumentStatus.EMBEDDING,
}
_DETAIL_MAX = 1000

# Erreurs définitives : inutile de réessayer (document à corriger ou à remplacer).
PERMANENT_ERRORS: tuple[type[Exception], ...] = (ParsingError, UnsupportedFormat)


class PermanentIngestionError(Exception):
    """Échec non récupérable par une simple nouvelle tentative."""


SessionFactory = async_sessionmaker[AsyncSession]


async def completed_stages(session: AsyncSession, document_id: uuid.UUID) -> set[Stage]:
    """Étapes dont le dernier événement (hors ``started``) est un succès."""
    rows = await session.execute(
        select(IngestionEvent.stage, IngestionEvent.status)
        .where(
            IngestionEvent.document_id == document_id,
            IngestionEvent.status != EventStatus.STARTED,
        )
        .order_by(IngestionEvent.id)
    )
    last: dict[Stage, EventStatus] = {}
    for stage, status in rows:
        if status is EventStatus.RESET:
            last.clear()
        else:
            last[stage] = status
    return {s for s, st in last.items() if st is EventStatus.SUCCEEDED}


async def reset_pipeline(session: AsyncSession, document_id: uuid.UUID) -> None:
    """Invalide toutes les étapes (réindexation forcée).

    La transaction est validée par l'appelant.
    """
    session.add(
        IngestionEvent(
            document_id=document_id,
            stage=Stage.PARSING,
            status=EventStatus.RESET,
            detail="réindexation demandée",
        )
    )


def _block_to_json(block: Block) -> dict[str, Any]:
    return dataclasses.asdict(block)


def _block_from_json(data: dict[str, Any]) -> Block:
    return Block(
        kind=data["kind"], text=data["text"], page_no=data.get("page_no"), level=data.get("level")
    )


async def _read_all(storage: StorageBackend, key: str) -> bytes:
    parts = [chunk async for chunk in storage.iter_bytes(key)]
    return b"".join(parts)


def parse_bytes(data: bytes) -> ParsedDocument:
    fmt = detect.detect_format(data)
    if fmt == "pdf":
        return pdf.parse_pdf(data)
    if fmt == "docx":
        return docx.parse_docx(data)
    if fmt == "xlsx":
        return xlsx.parse_xlsx(data)
    raise UnsupportedFormat(f"format non pris en charge : {fmt}")


def ocr_text_to_blocks(text: str, page_no: int) -> list[Block]:
    """Texte OCR d'une page → blocs (paragraphes séparés par des lignes vides ; titres repérés)."""
    blocks: list[Block] = []
    for para in (p.strip() for p in normalize_text(text).split("\n\n")):
        if not para:
            continue
        first = para.split("\n", 1)[0]
        is_heading = "\n" not in para and (
            parse_article_heading(first) is not None or parse_section_heading(first) is not None
        )
        blocks.append(Block("heading" if is_heading else "paragraph", para, page_no))
    return blocks


def price_items_from_blocks(blocks: list[Block]) -> list[tuple[int, int | None, PriceItem]]:
    """(index du tableau, page, poste) pour chaque tableau reconnu comme bordereau."""
    found: list[tuple[int, int | None, PriceItem]] = []
    table_index = 0
    for block in blocks:
        if block.kind != "table":
            continue
        for item in extract_price_items(markdown_to_rows(block.text), start_ordinal=len(found)):
            found.append((table_index, block.page_no, item))
        table_index += 1
    return found


class Pipeline:
    def __init__(
        self,
        sessionmaker: SessionFactory,
        storage: StorageBackend,
        *,
        parser: Callable[[bytes], ParsedDocument] = parse_bytes,
        chunker: Callable[[ParsedDocument], list[Chunk]] = chunking.chunk_document,
        embedder: EmbeddingProvider | None = None,
        embedding_batch_size: int = 32,
        ocr: OCRProvider | None = None,
        ocr_min_confidence: float = 0.6,
    ) -> None:
        self._sm = sessionmaker
        self._storage = storage
        self._parser = parser
        self._chunker = chunker
        self._embedder = embedder
        self._batch = max(1, embedding_batch_size)
        self._ocr = ocr
        self._ocr_min_conf = ocr_min_confidence

    # --- Suivi d'état (transactions courtes et indépendantes) -----------------
    async def _event(
        self,
        document_id: uuid.UUID,
        stage: Stage,
        status: EventStatus,
        attempt: int,
        detail: str | None = None,
        *,
        doc_status: DocumentStatus | None = None,
    ) -> None:
        async with self._sm() as s:
            s.add(
                IngestionEvent(
                    document_id=document_id,
                    stage=stage,
                    status=status,
                    attempt=attempt,
                    detail=detail[:_DETAIL_MAX] if detail else None,
                )
            )
            doc = await s.get(Document, document_id)
            if doc is not None and doc_status is not None:
                doc.status = doc_status
                if doc_status is DocumentStatus.FAILED:
                    doc.failed_stage = stage.value
                    doc.status_detail = detail[:_DETAIL_MAX] if detail else None
                else:
                    doc.failed_stage = None
                    doc.status_detail = None
            await s.commit()

    # --- Étapes -----------------------------------------------------------------
    async def _run_parsing(self, doc: Document) -> None:
        data = await _read_all(self._storage, doc.storage_key)
        parsed = await asyncio.to_thread(self._parser, data)
        async with self._sm() as s:
            await s.execute(delete(DocumentPage).where(DocumentPage.document_id == doc.id))
            await s.execute(delete(DocumentParse).where(DocumentParse.document_id == doc.id))
            s.add_all(
                DocumentPage(
                    document_id=doc.id,
                    page_no=p.page_no,
                    text=p.text,
                    char_count=p.char_count,
                    image_coverage=p.image_coverage,
                    needs_ocr=p.needs_ocr,
                )
                for p in parsed.pages
            )
            s.add(
                DocumentParse(
                    document_id=doc.id,
                    format=parsed.format,
                    parser_version=PARSER_VERSION,
                    blocks=[_block_to_json(b) for b in parsed.blocks],
                )
            )
            target = await s.get(Document, doc.id)
            if target is not None:
                target.page_count = parsed.page_count
            await s.commit()

    async def _run_ocr(self, doc: Document) -> None:
        """OCR des pages scannées, page par page (reprenable : une page traitée n'est pas refaite).

        Le texte reconnu est inséré dans les blocs sauvegardés, à la place de la page.
        Sans fournisseur OCR, les pages restent en attente (signalé dans ``status_detail``).
        """
        if self._ocr is None:
            return
        async with self._sm() as s:
            pending = (
                await s.scalars(
                    select(DocumentPage.page_no)
                    .where(DocumentPage.document_id == doc.id, DocumentPage.needs_ocr)
                    .order_by(DocumentPage.page_no)
                )
            ).all()
        if not pending:
            return
        data = await _read_all(self._storage, doc.storage_key)
        for page_no in pending:
            png = await asyncio.to_thread(render_page_png, data, page_no)
            result = await self._ocr.ocr_page(png)
            new_blocks = ocr_text_to_blocks(result.text, page_no)
            async with self._sm() as s:
                page = await s.get(DocumentPage, (doc.id, page_no))
                stored = await s.get(DocumentParse, doc.id)
                if page is None or stored is None:
                    raise RuntimeError("page ou résultat du parsing introuvable")
                kept = [b for b in stored.blocks if b.get("page_no") != page_no]
                merged = kept + [_block_to_json(b) for b in new_blocks]
                # Tri stable par page : l'ordre de lecture à l'intérieur d'une page est conservé.
                stored.blocks = sorted(merged, key=lambda b: b.get("page_no") or 0)
                page.text = "\n\n".join(b.text for b in new_blocks)
                page.extraction = "ocr"
                page.needs_ocr = False
                page.ocr_engine = result.model
                page.ocr_confidence = result.confidence
                await s.commit()

    async def _run_chunking(self, doc: Document) -> None:
        async with self._sm() as s:
            stored = await s.get(DocumentParse, doc.id)
            if stored is None:
                raise RuntimeError("résultat du parsing introuvable : relancer le parsing")
        parsed = ParsedDocument(
            format=stored.format,  # type: ignore[arg-type]
            blocks=[_block_from_json(b) for b in stored.blocks],
            page_count=doc.page_count,
        )
        chunks = await asyncio.to_thread(self._chunker, parsed)
        items = price_items_from_blocks(parsed.blocks)
        async with self._sm() as s:
            await s.execute(delete(PriceItemRow).where(PriceItemRow.document_id == doc.id))
            s.add_all(
                PriceItemRow(
                    document_id=doc.id,
                    ordinal=item.ordinal,
                    table_index=table_index,
                    page_no=page_no,
                    item_code=(item.item_code or "")[:64] or None,
                    designation=item.designation,
                    unit=(item.unit or "")[:32] or None,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    amount=item.amount,
                    currency=item.currency,
                    amount_check=item.amount_check,
                    raw=item.raw,
                )
                for table_index, page_no, item in items
            )
            await s.execute(delete(ChunkRow).where(ChunkRow.document_id == doc.id))
            s.add_all(
                ChunkRow(
                    document_id=doc.id,
                    ordinal=c.ordinal,
                    chunk_type=c.chunk_type,
                    content=c.content,
                    section_path=c.section_path,
                    article_ref=c.article_ref,
                    page_start=c.page_start,
                    page_end=c.page_end,
                    token_estimate=c.token_estimate,
                    search_meta=chunk_search_meta(doc.title),
                    search_text=chunk_search_text(c.section_path, c.content),
                )
                for c in chunks
            )
            await s.commit()

    async def _run_embedding(self, doc: Document) -> None:
        """Calcule les vecteurs manquants (ou d'un autre modèle) par lots ; reprenable."""
        if self._embedder is None:
            return  # recherche plein texte seule ; signalé dans status_detail
        model = self._embedder.model
        async with self._sm() as s:
            rows = (
                await s.execute(
                    select(ChunkRow.id, ChunkRow.section_path, ChunkRow.content)
                    .where(
                        ChunkRow.document_id == doc.id,
                        or_(ChunkRow.embedding.is_(None), ChunkRow.embedding_model != model),
                    )
                    .order_by(ChunkRow.ordinal)
                )
            ).all()
        for start in range(0, len(rows), self._batch):
            batch = rows[start : start + self._batch]
            texts = [chunk_embedding_text(doc.title, r.section_path, r.content) for r in batch]
            result = await self._embedder.embed(texts)
            async with self._sm() as s:
                for row, vector in zip(batch, result.vectors, strict=True):
                    await s.execute(
                        update(ChunkRow)
                        .where(ChunkRow.id == row.id)
                        .values(embedding=vector, embedding_model=result.model or model)
                    )
                await s.commit()

    # --- Orchestration ------------------------------------------------------------
    async def run(self, document_id: uuid.UUID, *, attempt: int = 1) -> DocumentStatus | None:
        """Exécute les étapes manquantes. Renvoie le statut final (None si document absent).

        Lève :class:`PermanentIngestionError` pour un document illisible (pas de reprise
        automatique) et relaie les autres exceptions (reprise par la file de tâches).
        """
        async with self._sm() as s:
            doc = await s.get(Document, document_id)
            if doc is None:
                logger.warning("document introuvable", extra={"document_id": str(document_id)})
                return None
            if doc.status is DocumentStatus.INDEXED:
                return doc.status
            done = await completed_stages(s, document_id)

        steps: dict[Stage, Callable[[Document], Awaitable[None]]] = {
            Stage.PARSING: self._run_parsing,
            Stage.OCR: self._run_ocr,
            Stage.CHUNKING: self._run_chunking,
            Stage.EMBEDDING: self._run_embedding,
        }
        for stage in STAGES:
            if stage in done:
                continue
            await self._event(
                document_id, stage, EventStatus.STARTED, attempt, doc_status=_STAGE_STATUS[stage]
            )
            try:
                await steps[stage](doc)
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                await self._event(
                    document_id,
                    stage,
                    EventStatus.FAILED,
                    attempt,
                    detail,
                    doc_status=DocumentStatus.FAILED,
                )
                logger.warning(
                    "étape d'ingestion en échec",
                    extra={"document_id": str(document_id), "stage": stage.value, "error": detail},
                )
                if isinstance(exc, PERMANENT_ERRORS):
                    raise PermanentIngestionError(detail) from exc
                raise
            await self._event(document_id, stage, EventStatus.SUCCEEDED, attempt)

        async with self._sm() as s:
            target = await s.get(Document, document_id)
            if target is None:
                return None
            pending_ocr = await s.scalar(
                select(func.count())
                .select_from(DocumentPage)
                .where(DocumentPage.document_id == document_id, DocumentPage.needs_ocr)
            )
            low_conf = await s.scalar(
                select(func.count())
                .select_from(DocumentPage)
                .where(
                    DocumentPage.document_id == document_id,
                    DocumentPage.extraction == "ocr",
                    DocumentPage.ocr_confidence < self._ocr_min_conf,
                )
            )
            mismatches = await s.scalar(
                select(func.count())
                .select_from(PriceItemRow)
                .where(
                    PriceItemRow.document_id == document_id,
                    PriceItemRow.amount_check == "mismatch",
                )
            )
            target.status = DocumentStatus.INDEXED
            target.failed_stage = None
            notes = []
            if pending_ocr:
                notes.append(f"{pending_ocr} page(s) scannée(s) sans OCR (aucun moteur configuré)")
            if low_conf:
                notes.append(f"{low_conf} page(s) OCR à faible confiance : vérification humaine")
            if mismatches:
                notes.append(f"{mismatches} ligne(s) de bordereau : Qté × PU ≠ montant")
            contents = (
                await s.scalars(select(ChunkRow.content).where(ChunkRow.document_id == document_id))
            ).all()
            suspicious = sum(1 for c in contents if detect_injection(c))
            if suspicious:
                # Les extraits restent traités comme des données ; on signale pour vérification.
                notes.append(f"{suspicious} passage(s) contenant des instructions suspectes")
                logger.warning(
                    "instructions suspectes dans un document",
                    extra={"document_id": str(document_id), "chunks": suspicious},
                )
            if self._embedder is None:
                notes.append("sans embeddings : recherche plein texte seule")
            target.status_detail = " ; ".join(notes) or None
            await s.commit()
        logger.info("document indexé", extra={"document_id": str(document_id)})
        return DocumentStatus.INDEXED
