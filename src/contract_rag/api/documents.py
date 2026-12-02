"""Routes des documents : import, consultation, statut, passages, reprise."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.service import record
from contract_rag.auth.acl import can_access_document, document_visibility_clause
from contract_rag.auth.deps import get_current_user
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings, get_settings
from contract_rag.core.db import get_session
from contract_rag.documents.models import Document, DocumentKind, DocumentStatus
from contract_rag.ingestion import tasks
from contract_rag.ingestion.models import ChunkRow, DocumentPage, IngestionEvent
from contract_rag.ingestion.service import IngestError, receive_document
from contract_rag.storage.base import StorageBackend
from contract_rag.storage.factory import get_storage

router = APIRouter(prefix="/v1/documents", tags=["documents"])
logger = logging.getLogger(__name__)
_READ_SIZE = 1024 * 1024


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class DocumentOut(_Out):
    id: uuid.UUID
    project_id: uuid.UUID
    contract_id: uuid.UUID | None
    kind: DocumentKind
    title: str
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    version_no: int
    previous_version_id: uuid.UUID | None
    is_current: bool
    kind_source: str
    status: DocumentStatus
    failed_stage: str | None
    status_detail: str | None
    page_count: int | None
    created_at: datetime
    updated_at: datetime


class UploadOut(BaseModel):
    document: DocumentOut
    duplicate: bool
    enqueued: bool


class EventOut(_Out):
    stage: str
    status: str
    attempt: int
    detail: str | None
    ts: datetime


class DocumentDetailOut(BaseModel):
    document: DocumentOut
    chunk_count: int
    pages_needing_ocr: list[int]
    events: list[EventOut]


class ChunkOut(_Out):
    id: uuid.UUID
    ordinal: int
    chunk_type: str
    section_path: str
    article_ref: str | None
    page_start: int | None
    page_end: int | None
    token_estimate: int
    content: str


def storage_dep(settings: Settings = Depends(get_settings)) -> StorageBackend:
    return get_storage(settings)


async def _visible_document(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID, *, write: bool = False
) -> Document:
    doc = await session.get(Document, document_id)
    # 404 aussi en cas de refus : ne pas révéler l'existence d'un document inaccessible.
    if doc is None or not await can_access_document(session, user, document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document introuvable")
    if write and not await can_access_document(session, user, document_id, write=True):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "droit d'écriture requis")
    return doc


@router.post("", response_model=UploadOut)
async def upload_document(
    response: Response,
    file: UploadFile = File(...),
    project_id: uuid.UUID = Form(...),
    kind: DocumentKind = Form(DocumentKind.AUTRE),
    title: str | None = Form(None, max_length=512),
    contract_id: uuid.UUID | None = Form(None),
    replaces_document_id: uuid.UUID | None = Form(None),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    storage: StorageBackend = Depends(storage_dep),
    settings: Settings = Depends(get_settings),
) -> UploadOut:
    async def content() -> AsyncIterator[bytes]:
        while chunk := await file.read(_READ_SIZE):
            yield chunk

    try:
        result = await receive_document(
            session,
            storage,
            user,
            project_id=project_id,
            content=content(),
            filename=file.filename,
            kind=kind,
            title=title,
            contract_id=contract_id,
            replaces_document_id=replaces_document_id,
            max_bytes=settings.max_upload_mb * 1024 * 1024,
        )
    except IngestError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc

    enqueued = False
    if not result.duplicate:
        try:
            enqueued = await tasks.enqueue_document(
                result.document.id, priority=tasks.PRIORITY_INTERACTIVE
            )
        except Exception:
            # Rattrapé par maintenance.requeue_stale ; l'import reste valide.
            logger.exception(
                "mise en file impossible", extra={"document_id": str(result.document.id)}
            )
    response.status_code = status.HTTP_200_OK if result.duplicate else status.HTTP_201_CREATED
    return UploadOut(
        document=DocumentOut.model_validate(result.document),
        duplicate=result.duplicate,
        enqueued=enqueued,
    )


@router.get("", response_model=list[DocumentOut])
async def list_documents(
    project_id: uuid.UUID | None = None,
    status_filter: DocumentStatus | None = Query(None, alias="status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[Document]:
    stmt = select(Document).where(document_visibility_clause(user))
    if project_id is not None:
        stmt = stmt.where(Document.project_id == project_id)
    if status_filter is not None:
        stmt = stmt.where(Document.status == status_filter)
    stmt = stmt.order_by(Document.created_at.desc(), Document.id).limit(limit).offset(offset)
    return list((await session.scalars(stmt)).all())


@router.get("/{document_id}", response_model=DocumentDetailOut)
async def get_document(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> DocumentDetailOut:
    doc = await _visible_document(session, user, document_id)
    chunk_count = await session.scalar(
        select(func.count()).select_from(ChunkRow).where(ChunkRow.document_id == document_id)
    )
    ocr_pages = await session.scalars(
        select(DocumentPage.page_no)
        .where(and_(DocumentPage.document_id == document_id, DocumentPage.needs_ocr))
        .order_by(DocumentPage.page_no)
    )
    events = await session.scalars(
        select(IngestionEvent)
        .where(IngestionEvent.document_id == document_id)
        .order_by(IngestionEvent.id)
    )
    return DocumentDetailOut(
        document=DocumentOut.model_validate(doc),
        chunk_count=chunk_count or 0,
        pages_needing_ocr=list(ocr_pages),
        events=[EventOut.model_validate(e) for e in events],
    )


@router.get("/{document_id}/chunks", response_model=list[ChunkOut])
async def list_chunks(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ChunkRow]:
    await _visible_document(session, user, document_id)
    rows = await session.scalars(
        select(ChunkRow).where(ChunkRow.document_id == document_id).order_by(ChunkRow.ordinal)
    )
    return list(rows)


@router.post("/{document_id}/retry", response_model=DocumentOut)
async def retry_document(
    document_id: uuid.UUID,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Document:
    if not user.can_write:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "droit d'écriture requis")
    doc = await _visible_document(session, user, document_id, write=True)
    if doc.status is not DocumentStatus.FAILED:
        raise HTTPException(status.HTTP_409_CONFLICT, "seul un document en échec peut être relancé")
    record(
        session,
        user=user,
        action="document.retry",
        resource_type="document",
        resource_id=doc.id,
        details={"failed_stage": doc.failed_stage},
        request=request,
    )
    await session.commit()
    await tasks.enqueue_document(doc.id, priority=tasks.PRIORITY_INTERACTIVE)
    return doc
