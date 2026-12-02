"""Pipeline d'ingestion idempotent et reprenable.

Étapes : ``parsing`` (lecture + pages + blocs sauvegardés), ``chunking`` (passages),
``embedding`` (vecteurs).
Chaque étape réussie est tracée dans ``ingestion_events`` ; une nouvelle exécution
saute les étapes déjà réussies : un échec au découpage reprend sans re-parser.
Étape ``embedding`` (lot 3) : vecteurs calculés par lots si un fournisseur est configuré.
L'OCR des pages scannées arrive au lot 4.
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

from contract_rag.ai.base import EmbeddingProvider
from contract_rag.documents.models import Document, DocumentStatus
from contract_rag.ingestion.models import (
    ChunkRow,
    DocumentPage,
    DocumentParse,
    EventStatus,
    IngestionEvent,
    Stage,
)
from contract_rag.parsing import chunking, detect, docx, pdf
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
from contract_rag.storage.base import StorageBackend

logger = logging.getLogger(__name__)

PARSER_VERSION = "lot2-1"
STAGES: tuple[Stage, ...] = (Stage.PARSING, Stage.CHUNKING, Stage.EMBEDDING)
_STAGE_STATUS = {
    Stage.PARSING: DocumentStatus.PARSING,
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
    raise UnsupportedFormat("XLSX : pris en charge au lot 4")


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
    ) -> None:
        self._sm = sessionmaker
        self._storage = storage
        self._parser = parser
        self._chunker = chunker
        self._embedder = embedder
        self._batch = max(1, embedding_batch_size)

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

    async def _run_chunking(self, doc: Document) -> None:
        async with self._sm() as s:
            stored = await s.get(DocumentParse, doc.id)
            if stored is None:
                raise RuntimeError("résultat du parsing introuvable : relancer le parsing")
        # Les pages scannées n'ont pas encore de texte : elles seront traitées au lot 4 (OCR).
        parsed = ParsedDocument(
            format=stored.format,  # type: ignore[arg-type]
            blocks=[_block_from_json(b) for b in stored.blocks],
            page_count=doc.page_count,
        )
        chunks = await asyncio.to_thread(self._chunker, parsed)
        async with self._sm() as s:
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
            target.status = DocumentStatus.INDEXED
            target.failed_stage = None
            notes = []
            if pending_ocr:
                notes.append(f"{pending_ocr} page(s) scannée(s) en attente d'OCR (lot 4)")
            if self._embedder is None:
                notes.append("sans embeddings : recherche plein texte seule")
            target.status_detail = " ; ".join(notes) or None
            await s.commit()
        logger.info("document indexé", extra={"document_id": str(document_id)})
        return DocumentStatus.INDEXED
