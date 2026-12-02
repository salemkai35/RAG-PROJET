"""Comparaisons (champs, bordereaux), exports Excel et téléchargements signés."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.service import record
from contract_rag.auth.acl import can_access_document
from contract_rag.auth.deps import get_current_user
from contract_rag.auth.models import User, UserGroup
from contract_rag.auth.principal import CurrentUser
from contract_rag.comparison.bordereau import compare_bordereaux
from contract_rag.comparison.data import (
    ResolveError,
    load_facts,
    load_price_lines,
    resolve_document,
    to_ref,
)
from contract_rag.comparison.fields import compare_fields
from contract_rag.comparison.types import ExchangeRate
from contract_rag.core.config import ConfigError, Settings, get_settings
from contract_rag.core.db import get_session
from contract_rag.documents.models import Document
from contract_rag.extraction.schema import FieldName
from contract_rag.reporting.excel import (
    ReportMeta,
    bordereau_comparison_xlsx,
    fields_comparison_xlsx,
)
from contract_rag.reporting.links import (
    InvalidLink,
    LinkKind,
    SignedLink,
    sign_link,
    verify_link,
)
from contract_rag.reporting.models import XLSX_MIME, Report
from contract_rag.storage.base import StorageBackend
from contract_rag.storage.factory import get_storage

router = APIRouter(prefix="/v1", tags=["comparaisons"])
downloads = APIRouter(prefix="/dl", tags=["téléchargements"])

DEFAULT_FIELDS = [
    FieldName.CONTRACTOR,
    FieldName.SIGNED_DATE,
    FieldName.AMOUNT_HT,
    FieldName.AMOUNT_TTC,
    FieldName.DURATION,
    FieldName.ADVANCE_RATE,
    FieldName.RETENTION_RATE,
    FieldName.PERFORMANCE_BOND_RATE,
    FieldName.PENALTY_RATE,
    FieldName.PENALTY_CAP_RATE,
    FieldName.WARRANTY_PERIOD,
]


class RateIn(BaseModel):
    from_currency: str = Field(pattern=r"^[A-Z]{3}$")
    to_currency: str = Field(pattern=r"^[A-Z]{3}$")
    rate: Decimal = Field(gt=0)
    as_of: date
    source: str = Field(min_length=1, max_length=200)

    def to_rate(self) -> ExchangeRate:
        return ExchangeRate(
            self.from_currency, self.to_currency, self.rate, self.as_of, self.source
        )


class FieldsCompareIn(BaseModel):
    documents: list[str] = Field(min_length=2, max_length=10)  # id, titre, fichier ou n°
    reference: str | None = None  # par défaut le premier document
    fields: list[FieldName] | None = None
    exchange_rates: list[RateIn] = Field(default_factory=list)
    export: bool = False


class BordereauCompareIn(BaseModel):
    document_a: str
    document_b: str
    exchange_rates: list[RateIn] = Field(default_factory=list)
    export: bool = False


def _json(payload: Any, status_code: int = 200) -> JSONResponse:
    # Les Decimal sont transmis en chaînes : aucune perte de précision côté client.
    return JSONResponse(
        jsonable_encoder(payload, custom_encoder={Decimal: str}), status_code=status_code
    )


def storage_dep(settings: Settings = Depends(get_settings)) -> StorageBackend:
    return get_storage(settings)


async def _resolve(session: AsyncSession, user: CurrentUser, ref: str) -> Document:
    try:
        return await resolve_document(session, user, ref)
    except ResolveError as exc:
        detail: Any = exc.message
        if exc.candidates:
            detail = {"message": exc.message, "candidates": exc.candidates}
        raise HTTPException(exc.status_code, detail) from exc


def _sign(
    settings: Settings, kind: LinkKind, resource_id: uuid.UUID, user_id: uuid.UUID
) -> SignedLink:
    try:
        return sign_link(settings, kind, resource_id, user_id)
    except ConfigError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "téléchargements non configurés"
        ) from exc


async def _report_accessible(session: AsyncSession, user: CurrentUser, report: Report) -> bool:
    """Le rapport appartient à l'utilisateur (ou admin) ET il lit toujours chaque source."""
    if report.created_by != user.id and not user.is_admin:
        return False
    for raw in report.params.get("source_document_ids", []):
        if not await can_access_document(session, user, uuid.UUID(raw)):
            return False
    return True


def _safe_filename(title: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("_")[:80] or "rapport"
    return f"{stem}_{datetime.now(UTC):%Y%m%d_%H%M%S}.xlsx"


async def _store_report(
    session: AsyncSession,
    storage: StorageBackend,
    settings: Settings,
    user: CurrentUser,
    *,
    kind: Literal["fields_comparison", "bordereau_comparison"],
    title: str,
    params: dict[str, Any],
    data: bytes,
    source_ids: list[uuid.UUID],
    request: Request,
) -> dict[str, Any]:
    stored = await storage.put_bytes(data)
    report = Report(
        kind=kind,
        title=title[:255],
        filename=_safe_filename(title),
        params={
            **jsonable_encoder(params, custom_encoder={Decimal: str}),
            "source_document_ids": [str(d) for d in source_ids],
        },
        storage_key=stored.key,
        size_bytes=stored.size,
        created_by=user.id,
    )
    session.add(report)
    await session.flush()
    record(
        session,
        user=user,
        action="report.create",
        resource_type="report",
        resource_id=report.id,
        details={"kind": kind, "size": stored.size},
        request=request,
    )
    await session.commit()
    link = _sign(settings, "report", report.id, user.id)
    return {"report_id": report.id, "download_url": link.url, "expires_at": link.expires_at}


def _meta(user: CurrentUser, title: str, params: dict[str, str]) -> ReportMeta:
    return ReportMeta(
        title=title,
        generated_by=user.display_name or user.email,
        generated_at=datetime.now(UTC),
        parameters=params,
    )


@router.post("/compare/fields")
async def compare_fields_route(
    body: FieldsCompareIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    storage: StorageBackend = Depends(storage_dep),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    docs = [await _resolve(session, user, ref) for ref in body.documents]
    if len({d.id for d in docs}) != len(docs):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "documents en double")
    reference = await _resolve(session, user, body.reference) if body.reference else docs[0]
    if reference.id not in {d.id for d in docs}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "référence hors de la liste")
    fields = [f.value for f in (body.fields or DEFAULT_FIELDS)]
    facts = await load_facts(session, [d.id for d in docs])
    result = compare_fields(
        [to_ref(d) for d in docs],
        facts,
        fields,
        reference_id=reference.id,
        rates=[r.to_rate() for r in body.exchange_rates],
    )
    payload: dict[str, Any] = {"comparison": result}
    record(
        session,
        user=user,
        action="compare.fields",
        details={"documents": [str(d.id) for d in docs], "fields": fields},
        request=request,
    )
    await session.commit()
    if body.export:
        title = "Comparaison - " + " vs ".join(d.title for d in docs)[:200]
        params = {
            "documents": ", ".join(d.original_filename for d in docs),
            "référence": reference.title,
        }
        data = await asyncio.to_thread(fields_comparison_xlsx, result, _meta(user, title, params))
        payload["report"] = await _store_report(
            session,
            storage,
            settings,
            user,
            kind="fields_comparison",
            title=title,
            params=body.model_dump(mode="json"),
            data=data,
            source_ids=[d.id for d in docs],
            request=request,
        )
    return _json(payload)


@router.post("/compare/bordereaux")
async def compare_bordereaux_route(
    body: BordereauCompareIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    storage: StorageBackend = Depends(storage_dep),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    doc_a = await _resolve(session, user, body.document_a)
    doc_b = await _resolve(session, user, body.document_b)
    if doc_a.id == doc_b.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "documents identiques")
    lines_a = await load_price_lines(session, doc_a.id)
    lines_b = await load_price_lines(session, doc_b.id)
    if not lines_a or not lines_b:
        missing = doc_a.title if not lines_a else doc_b.title
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"aucun bordereau de prix extrait pour « {missing} »",
        )
    result = compare_bordereaux(
        to_ref(doc_a),
        lines_a,
        to_ref(doc_b),
        lines_b,
        rates=[r.to_rate() for r in body.exchange_rates],
    )
    payload: dict[str, Any] = {"comparison": result}
    record(
        session,
        user=user,
        action="compare.bordereaux",
        details={"a": str(doc_a.id), "b": str(doc_b.id)},
        request=request,
    )
    await session.commit()
    if body.export:
        title = f"Bordereaux - {doc_a.title} vs {doc_b.title}"
        params = {"A": doc_a.original_filename, "B": doc_b.original_filename}
        data = await asyncio.to_thread(
            bordereau_comparison_xlsx, result, _meta(user, title, params)
        )
        payload["report"] = await _store_report(
            session,
            storage,
            settings,
            user,
            kind="bordereau_comparison",
            title=title,
            params=body.model_dump(mode="json"),
            data=data,
            source_ids=[doc_a.id, doc_b.id],
            request=request,
        )
    return _json(payload)


@router.get("/reports/{report_id}/link")
async def report_link(
    report_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    report = await session.get(Report, report_id)
    if report is None or not await _report_accessible(session, user, report):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rapport introuvable")
    link = _sign(settings, "report", report.id, user.id)
    return {"download_url": link.url, "expires_at": link.expires_at}


@router.get("/documents/{document_id}/link")
async def document_link(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not await can_access_document(session, user, document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document introuvable")
    link = _sign(settings, "document", document_id, user.id)
    return {"download_url": link.url, "expires_at": link.expires_at}


async def _link_user(session: AsyncSession, user_id: uuid.UUID) -> CurrentUser | None:
    from sqlalchemy import select

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    groups = frozenset(
        (
            await session.scalars(select(UserGroup.group_id).where(UserGroup.user_id == user.id))
        ).all()
    )
    return CurrentUser(user.id, user.email, user.display_name, user.role, groups)


def _disposition(filename: str) -> str:
    from urllib.parse import quote

    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "fichier"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


@downloads.get("/{kind}/{resource_id}")
async def download(
    kind: str,
    resource_id: uuid.UUID,
    request: Request,
    u: str = Query(...),
    exp: str = Query(...),
    sig: str = Query(..., max_length=128),
    session: AsyncSession = Depends(get_session),
    storage: StorageBackend = Depends(storage_dep),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    try:
        user_id = verify_link(settings, kind, resource_id, u, exp, sig)
    except ConfigError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "téléchargements non configurés"
        ) from exc
    except InvalidLink as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "lien invalide ou expiré") from exc
    user = await _link_user(session, user_id)
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "lien invalide ou expiré")
    if kind == "report":
        report = await session.get(Report, resource_id)
        if report is None or not await _report_accessible(session, user, report):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "fichier introuvable")
        key, filename, mime = report.storage_key, report.filename, XLSX_MIME
    else:
        doc = await session.get(Document, resource_id)
        if doc is None or not await can_access_document(session, user, resource_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "fichier introuvable")
        key, filename, mime = doc.storage_key, doc.original_filename, doc.mime_type
    record(
        session,
        user=user,
        action=f"download.{kind}",
        resource_type=kind,
        resource_id=resource_id,
        request=request,
    )
    await session.commit()
    return StreamingResponse(
        storage.iter_bytes(key),
        media_type=mime,
        headers={
            "Content-Disposition": _disposition(filename),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
