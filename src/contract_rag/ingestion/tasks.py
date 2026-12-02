"""Tâches Procrastinate de l'ingestion et mise en file."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from procrastinate import JobContext, RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select

from contract_rag.ai.base import EmbeddingProvider, OCRProvider, ProviderNotConfigured
from contract_rag.ai.registry import build_embeddings, build_ocr
from contract_rag.core.config import Settings, get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import Document, DocumentStatus
from contract_rag.ingestion.pipeline import PermanentIngestionError, Pipeline
from contract_rag.storage.factory import get_storage
from contract_rag.worker import app

logger = logging.getLogger(__name__)

PRIORITY_INTERACTIVE = 10  # import unitaire depuis Open WebUI
PRIORITY_BULK = 0  # import en masse
STALE_AFTER = timedelta(minutes=15)
_IN_PROGRESS = (
    DocumentStatus.RECEIVED,
    DocumentStatus.PARSING,
    DocumentStatus.OCR,
    DocumentStatus.CHUNKING,
    DocumentStatus.EMBEDDING,
)


def optional_embedder(settings: Settings) -> EmbeddingProvider | None:
    try:
        return build_embeddings(settings)
    except ProviderNotConfigured:
        return None


def optional_ocr(settings: Settings) -> OCRProvider | None:
    try:
        return build_ocr(settings)
    except ProviderNotConfigured:
        return None


def _lock(document_id: uuid.UUID) -> str:
    return f"doc:{document_id}"


@app.task(
    queue="ingest",
    name="ingest.process_document",
    pass_context=True,
    # Reprises pour les erreurs transitoires ; les erreurs définitives ne sont pas relancées.
    retry=RetryStrategy(max_attempts=3, exponential_wait=10),
)
async def process_document(context: JobContext, document_id: str) -> str:
    attempt = (context.job.attempts or 0) + 1
    settings = get_settings()
    pipeline = Pipeline(
        get_sessionmaker(),
        get_storage(settings),
        embedder=optional_embedder(settings),
        embedding_batch_size=settings.embedding_batch_size,
        ocr=optional_ocr(settings),
        ocr_min_confidence=settings.ocr_min_confidence,
    )
    try:
        status = await pipeline.run(uuid.UUID(document_id), attempt=attempt)
    except PermanentIngestionError:
        return "failed"
    return status.value if status else "missing"


async def enqueue_document(document_id: uuid.UUID, *, priority: int = PRIORITY_BULK) -> bool:
    """Met le document en file. Renvoie False s'il y est déjà (verrou de mise en file)."""
    lock = _lock(document_id)
    try:
        await process_document.configure(
            lock=lock, queueing_lock=lock, priority=priority
        ).defer_async(document_id=str(document_id))
    except AlreadyEnqueued:
        return False
    return True


@app.periodic(cron="*/5 * * * *", periodic_id="requeue_stale")
@app.task(queue="maintenance", name="maintenance.requeue_stale")
async def requeue_stale(timestamp: int) -> int:
    """Remet en file les documents bloqués (mise en file perdue, worker arrêté en cours d'étape)."""
    limit = datetime.now(UTC) - STALE_AFTER
    async with get_sessionmaker()() as s:
        ids = (
            await s.scalars(
                select(Document.id).where(
                    Document.status.in_(_IN_PROGRESS), Document.updated_at < limit
                )
            )
        ).all()
    count = 0
    for doc_id in ids:
        if await enqueue_document(doc_id):
            count += 1
    if count:
        logger.info("documents remis en file", extra={"count": count})
    return count
