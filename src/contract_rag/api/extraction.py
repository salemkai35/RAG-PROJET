"""Champs extraits (sourcés), validation humaine et recherche transversale."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.service import record
from contract_rag.auth.acl import can_access_document, document_visibility_clause
from contract_rag.auth.deps import get_current_user
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.db import get_session
from contract_rag.documents.models import Document, DocumentKind, DocumentStatus
from contract_rag.extraction.models import ExtractedField, ReviewStatus
from contract_rag.extraction.queries import fact_clauses
from contract_rag.extraction.schema import CATALOG, FieldName
from contract_rag.extraction.values import ValueError_, parse_value
from contract_rag.ingestion import tasks
from contract_rag.ingestion.models import ChunkRow
from contract_rag.search.schemas import FactFilters
from contract_rag.search.text import fold

router = APIRouter(prefix="/v1", tags=["extraction"])


class FieldOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    field: str
    label: str = ""
    value_text: str
    value_num: Decimal | None
    value_date: date | None
    unit: str | None
    provenance: str
    confidence: float
    extractor: str
    chunk_id: uuid.UUID | None
    page_no: int | None
    article_ref: str | None
    quote: str
    is_selected: bool
    status: str
    original_value_text: str | None
    review_comment: str | None
    reviewed_at: datetime | None


class ReviewIn(BaseModel):
    action: Literal["validate", "reject", "correct"]
    value: str | None = Field(default=None, max_length=2000)  # obligatoire pour « correct »
    comment: str | None = Field(default=None, max_length=2000)


class TransversalIn(BaseModel):
    facts: FactFilters = Field(default_factory=FactFilters)
    project_ids: list[uuid.UUID] | None = None
    kinds: list[DocumentKind] | None = None
    text: str | None = Field(default=None, max_length=500)  # mots devant figurer dans le document
    limit: int = Field(default=50, ge=1, le=500)


class TransversalRow(BaseModel):
    document_id: uuid.UUID
    title: str
    original_filename: str
    kind: DocumentKind
    facts: dict[str, FieldOut]


def _out(row: ExtractedField) -> FieldOut:
    out = FieldOut.model_validate(row)
    spec = CATALOG.get(FieldName(row.field)) if row.field in FieldName._value2member_map_ else None
    out.label = spec.label if spec else row.field
    return out


async def _doc_or_404(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID, *, write: bool = False
) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None or not await can_access_document(session, user, document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document introuvable")
    if write and not (
        user.can_write and await can_access_document(session, user, document_id, write=True)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "droit d'écriture requis")
    return doc


@router.get("/documents/{document_id}/fields", response_model=list[FieldOut])
async def list_fields(
    document_id: uuid.UUID,
    all_candidates: bool = False,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[FieldOut]:
    await _doc_or_404(session, user, document_id)
    stmt = select(ExtractedField).where(ExtractedField.document_id == document_id)
    if not all_candidates:
        stmt = stmt.where(ExtractedField.is_selected.is_(True))
    rows = (
        await session.scalars(stmt.order_by(ExtractedField.field, ExtractedField.confidence.desc()))
    ).all()
    return [_out(r) for r in rows]


@router.post("/documents/{document_id}/extract", status_code=status.HTTP_202_ACCEPTED)
async def request_extraction(
    document_id: uuid.UUID,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    doc = await _doc_or_404(session, user, document_id, write=True)
    if doc.status is not DocumentStatus.INDEXED:
        raise HTTPException(status.HTTP_409_CONFLICT, "document pas encore indexé")
    record(
        session,
        user=user,
        action="extraction.request",
        resource_type="document",
        resource_id=doc.id,
        request=request,
    )
    await session.commit()
    enqueued = await tasks.enqueue_extraction(doc.id, priority=tasks.PRIORITY_INTERACTIVE)
    return {"enqueued": enqueued}


@router.patch("/fields/{field_id}", response_model=FieldOut)
async def review_field(
    field_id: uuid.UUID,
    body: ReviewIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> FieldOut:
    row = await session.get(ExtractedField, field_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "valeur introuvable")
    await _doc_or_404(session, user, row.document_id, write=True)
    before = row.value_text
    now = datetime.now(UTC)

    if body.action in ("validate", "correct") and not row.is_selected:
        # Une alternative devient la valeur retenue : l'ancienne n'est plus sélectionnée.
        current = await session.scalar(
            select(ExtractedField).where(
                ExtractedField.document_id == row.document_id,
                ExtractedField.field == row.field,
                ExtractedField.is_selected.is_(True),
            )
        )
        if current is not None:
            current.is_selected = False
            await session.flush()
        row.is_selected = True

    if body.action == "validate":
        row.status = ReviewStatus.VALIDATED
    elif body.action == "correct":
        if not body.value:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "valeur corrigée requise")
        try:
            parsed = parse_value(FieldName(row.field), body.value)
        except ValueError_ as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        row.original_value_text = row.original_value_text or row.value_text
        row.value_text = body.value.strip()
        row.value_num, row.value_date, row.unit = parsed.value_num, parsed.value_date, parsed.unit
        row.status = ReviewStatus.CORRECTED
    else:
        row.status = ReviewStatus.REJECTED
        if row.is_selected:
            row.is_selected = False
            await session.flush()
            # La meilleure alternative non rejetée devient la valeur retenue.
            alternative = await session.scalar(
                select(ExtractedField)
                .where(
                    ExtractedField.document_id == row.document_id,
                    ExtractedField.field == row.field,
                    ExtractedField.id != row.id,
                    ExtractedField.status != ReviewStatus.REJECTED,
                )
                .order_by(ExtractedField.confidence.desc())
                .limit(1)
            )
            if alternative is not None:
                alternative.is_selected = True
    row.reviewed_by, row.reviewed_at, row.review_comment = user.id, now, body.comment
    record(
        session,
        user=user,
        action=f"extraction.{body.action}",
        resource_type="extracted_field",
        resource_id=row.id,
        details={"field": row.field, "before": before[:500], "after": row.value_text[:500]},
        request=request,
    )
    await session.commit()
    return _out(row)


@router.post("/contracts/search", response_model=list[TransversalRow])
async def transversal_search(
    body: TransversalIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[TransversalRow]:
    """Documents filtrés sur leurs valeurs extraites (entreprise, montant, dates, délai…)."""
    stmt = select(Document).where(
        Document.status == DocumentStatus.INDEXED,
        Document.is_current.is_(True),
        document_visibility_clause(user),
        *fact_clauses(body.facts),
    )
    if body.project_ids:
        stmt = stmt.where(Document.project_id.in_(body.project_ids))
    if body.kinds:
        stmt = stmt.where(Document.kind.in_(body.kinds))
    if body.text:
        tsq = func.plainto_tsquery("french", fold(body.text))
        stmt = stmt.where(
            exists().where(ChunkRow.document_id == Document.id, ChunkRow.tsv.op("@@")(tsq))
        )
    docs = (await session.scalars(stmt.order_by(Document.title).limit(body.limit))).all()
    facts_rows = (
        await session.scalars(
            select(ExtractedField).where(
                ExtractedField.document_id.in_([d.id for d in docs]),
                ExtractedField.is_selected.is_(True),
                ExtractedField.status != ReviewStatus.REJECTED,
            )
        )
    ).all()
    by_doc: dict[uuid.UUID, dict[str, FieldOut]] = {}
    for f in facts_rows:
        by_doc.setdefault(f.document_id, {})[f.field] = _out(f)
    record(
        session,
        user=user,
        action="contracts.search",
        details={"filters": body.model_dump(mode="json"), "results": len(docs)},
        request=request,
    )
    await session.commit()
    return [
        TransversalRow(
            document_id=d.id,
            title=d.title,
            original_filename=d.original_filename,
            kind=d.kind,
            facts=by_doc.get(d.id, {}),
        )
        for d in docs
    ]
