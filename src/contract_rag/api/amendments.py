"""Avenants : rattachement, modifications (validation humaine) et état consolidé à une date."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.amendments.consolidation import consolidate
from contract_rag.amendments.models import PENDING, REJECTED, VALIDATED, Amendment, AmendmentChange
from contract_rag.amendments.service import load_amendment_records, load_base_facts
from contract_rag.audit.service import record
from contract_rag.auth.acl import can_access_document, document_visibility_clause
from contract_rag.auth.deps import get_current_user
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.db import get_session
from contract_rag.documents.models import Document, DocumentKind

router = APIRouter(prefix="/v1", tags=["avenants"])


class LinkReviewIn(BaseModel):
    action: Literal["validate", "reject", "relink"]
    base_document_id: uuid.UUID | None = None  # obligatoire pour « relink »


class ChangeReviewIn(BaseModel):
    action: Literal["validate", "reject", "correct"]
    amount_delta: Decimal | None = None
    new_amount: Decimal | None = None
    duration_delta_days: Decimal | None = None
    new_duration_days: Decimal | None = None
    comment: str | None = Field(default=None, max_length=2000)


def _json(payload: Any) -> JSONResponse:
    return JSONResponse(jsonable_encoder(payload, custom_encoder={Decimal: str}))


async def _readable(session: AsyncSession, user: CurrentUser, doc_id: uuid.UUID) -> Document:
    doc = await session.get(Document, doc_id)
    if doc is None or not await can_access_document(session, user, doc_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document introuvable")
    return doc


async def _require_write(session: AsyncSession, user: CurrentUser, doc_id: uuid.UUID) -> None:
    if not (user.can_write and await can_access_document(session, user, doc_id, write=True)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "droit d'écriture requis")


def _amendment_dict(a: Amendment, changes: list[AmendmentChange]) -> dict[str, Any]:
    return {
        "id": a.id,
        "document_id": a.document_id,
        "base_document_id": a.base_document_id,
        "number": a.number,
        "base_reference": a.base_reference,
        "base_reference_quote": a.base_reference_quote,
        "signed_date": a.signed_date,
        "effective_date": a.effective_date,
        "effective_rule": a.effective_rule,
        "link_status": a.link_status,
        "link_method": a.link_method,
        "link_confidence": a.link_confidence,
        "changes": [
            {
                k: getattr(c, k)
                for k in (
                    "id",
                    "ordinal",
                    "change_type",
                    "topic",
                    "target_article_ref",
                    "clause_title",
                    "after_text",
                    "quote",
                    "page_no",
                    "confidence",
                    "provenance",
                    "amount_delta",
                    "new_amount",
                    "amount_basis",
                    "currency",
                    "duration_delta_days",
                    "new_duration_days",
                    "duration_approx",
                    "status",
                    "review_comment",
                )
            }
            for c in changes
        ],
    }


async def _changes(session: AsyncSession, amendment_id: uuid.UUID) -> list[AmendmentChange]:
    return list(
        (
            await session.scalars(
                select(AmendmentChange)
                .where(AmendmentChange.amendment_id == amendment_id)
                .order_by(AmendmentChange.ordinal)
            )
        ).all()
    )


@router.get("/documents/{document_id}/amendments")
async def document_amendments(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Pour un avenant : son rattachement et ses modifications. Pour un marché : ses avenants."""
    doc = await _readable(session, user, document_id)
    if doc.kind is DocumentKind.AVENANT:
        a = await session.scalar(select(Amendment).where(Amendment.document_id == doc.id))
        items = [a] if a else []
    else:
        items = list(
            (
                await session.scalars(
                    select(Amendment)
                    .join(Document, Document.id == Amendment.document_id)
                    .where(Amendment.base_document_id == doc.id, document_visibility_clause(user))
                    .order_by(Amendment.effective_date, Amendment.signed_date, Amendment.number)
                )
            ).all()
        )
    return _json([_amendment_dict(a, await _changes(session, a.id)) for a in items])


@router.patch("/amendments/{amendment_id}")
async def review_link(
    amendment_id: uuid.UUID,
    body: LinkReviewIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    a = await session.get(Amendment, amendment_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "avenant introuvable")
    await _readable(session, user, a.document_id)
    await _require_write(session, user, a.document_id)
    before = a.base_document_id
    if body.action == "relink":
        if body.base_document_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "base_document_id requis")
        base = await _readable(session, user, body.base_document_id)
        if base.id == a.document_id or base.kind is DocumentKind.AVENANT:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "marché de base invalide")
        a.base_document_id, a.link_method, a.link_confidence = base.id, "manual", 1.0
        a.link_status = VALIDATED
    elif body.action == "validate":
        if a.base_document_id is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "aucun marché proposé : utiliser « relink »"
            )
        await _readable(session, user, a.base_document_id)
        a.link_status = VALIDATED
    else:
        a.link_status = REJECTED
    a.reviewed_by, a.reviewed_at = user.id, datetime.now(UTC)
    record(
        session,
        user=user,
        action=f"amendment.{body.action}",
        resource_type="amendment",
        resource_id=a.id,
        details={"before": str(before), "after": str(a.base_document_id)},
        request=request,
    )
    await session.commit()
    return _json(_amendment_dict(a, await _changes(session, a.id)))


@router.patch("/amendment-changes/{change_id}")
async def review_change(
    change_id: uuid.UUID,
    body: ChangeReviewIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    c = await session.get(AmendmentChange, change_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "modification introuvable")
    a = await session.get(Amendment, c.amendment_id)
    assert a is not None  # noqa: S101 - clé étrangère
    await _readable(session, user, a.document_id)
    await _require_write(session, user, a.document_id)
    before = {
        "amount_delta": c.amount_delta,
        "new_amount": c.new_amount,
        "duration_delta_days": c.duration_delta_days,
        "new_duration_days": c.new_duration_days,
    }
    if body.action == "correct":
        values = body.model_dump(include=set(before), exclude_unset=True)
        if not values:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "aucune valeur corrigée")
        for key, value in values.items():
            setattr(c, key, value)
        c.status = VALIDATED
    else:
        c.status = VALIDATED if body.action == "validate" else REJECTED
    c.reviewed_by, c.reviewed_at, c.review_comment = user.id, datetime.now(UTC), body.comment
    record(
        session,
        user=user,
        action=f"amendment_change.{body.action}",
        resource_type="amendment_change",
        resource_id=c.id,
        details={"before": jsonable_encoder(before, custom_encoder={Decimal: str})},
        request=request,
    )
    await session.commit()
    return _json(_amendment_dict(a, await _changes(session, a.id)))


@router.get("/contracts/{document_id}/consolidated")
async def consolidated(
    document_id: uuid.UUID,
    request: Request,
    at: date | None = None,
    include_unvalidated: bool = False,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """État du marché à la date ``at`` (aujourd'hui par défaut) : montant, délai, clauses."""
    base = await _readable(session, user, document_id)
    if base.kind is DocumentKind.AVENANT:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "indiquer le marché de base")
    visible = set(
        (await session.scalars(select(Document.id).where(document_visibility_clause(user)))).all()
    )
    facts = await load_base_facts(session, base)
    records = await load_amendment_records(session, base.id, visible)
    state = consolidate(
        facts, records, as_of=at or date.today(), include_unvalidated=include_unvalidated
    )
    pending = sum(1 for r in records for ch in r.changes if not ch.validated) + sum(
        1 for r in records if not r.link_validated
    )
    record(
        session,
        user=user,
        action="contract.consolidated",
        resource_type="document",
        resource_id=base.id,
        details={"at": str(at), "include_unvalidated": include_unvalidated},
        request=request,
    )
    await session.commit()
    return _json(
        {
            "state": state,
            "pending_reviews": pending,
            "status_values": [PENDING, VALIDATED, REJECTED],
        }
    )
