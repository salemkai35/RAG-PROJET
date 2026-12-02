"""Chargement des données à comparer depuis la base (droits d'accès appliqués)."""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.auth.acl import document_visibility_clause
from contract_rag.auth.principal import CurrentUser
from contract_rag.comparison.types import DocumentRef, FactValue, PriceLine
from contract_rag.documents.models import Contract, Document, DocumentStatus
from contract_rag.extraction.models import ExtractedField, ReviewStatus
from contract_rag.ingestion.models import PriceItemRow

MAX_DOCUMENTS = 10


class ResolveError(Exception):
    """Référence de document introuvable ou ambiguë."""

    def __init__(self, message: str, status_code: int, candidates: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.candidates = candidates or []


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def resolve_document(session: AsyncSession, user: CurrentUser, ref: str) -> Document:
    """``ref`` = identifiant, titre, nom de fichier ou n° de contrat (sous-chaîne).

    Une correspondance exacte du titre ou du nom de fichier l'emporte ; sinon la référence
    doit désigner UN seul document accessible (sinon 409 avec la liste des candidats).
    """
    base = select(Document).where(
        Document.status == DocumentStatus.INDEXED,
        Document.is_current.is_(True),
        document_visibility_clause(user),
    )
    ref = ref.strip()
    try:
        doc_id = uuid.UUID(ref)
    except ValueError:
        doc_id = None
    if doc_id is not None:
        doc = await session.scalar(base.where(Document.id == doc_id))
        if doc is None:
            raise ResolveError(f"document introuvable : {ref}", 404)
        return doc
    exact = (
        await session.scalars(
            base.where(or_(Document.title == ref, Document.original_filename == ref))
        )
    ).all()
    if len(exact) == 1:
        return exact[0]
    pattern = f"%{_like_escape(ref)}%"
    found = (
        await session.scalars(
            base.outerjoin(Contract, Contract.id == Document.contract_id)
            .where(
                or_(
                    Document.title.ilike(pattern, escape="\\"),
                    Document.original_filename.ilike(pattern, escape="\\"),
                    Contract.number.ilike(pattern, escape="\\"),
                )
            )
            .order_by(Document.title)
            .limit(MAX_DOCUMENTS + 1)
        )
    ).all()
    if not found:
        raise ResolveError(f"aucun document accessible ne correspond à « {ref} »", 404)
    if len(found) > 1:
        raise ResolveError(
            f"« {ref} » désigne plusieurs documents : précisez",
            409,
            [d.original_filename for d in found[:MAX_DOCUMENTS]],
        )
    return found[0]


def to_ref(doc: Document) -> DocumentRef:
    return DocumentRef(doc.id, doc.title, doc.original_filename)


async def load_facts(
    session: AsyncSession, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, FactValue]]:
    rows = (
        await session.scalars(
            select(ExtractedField).where(
                ExtractedField.document_id.in_(document_ids),
                ExtractedField.is_selected.is_(True),
                ExtractedField.status != ReviewStatus.REJECTED,
            )
        )
    ).all()
    out: dict[uuid.UUID, dict[str, FactValue]] = {d: {} for d in document_ids}
    for r in rows:
        out[r.document_id][r.field] = FactValue(
            document_id=r.document_id,
            field=r.field,
            value_text=r.value_text,
            value_num=r.value_num,
            value_date=r.value_date,
            unit=r.unit,
            provenance=r.provenance,
            confidence=r.confidence,
            status=r.status,
            page_no=r.page_no,
            article_ref=r.article_ref,
            quote=r.quote,
        )
    return out


async def load_price_lines(session: AsyncSession, document_id: uuid.UUID) -> list[PriceLine]:
    rows = (
        await session.scalars(
            select(PriceItemRow)
            .where(PriceItemRow.document_id == document_id)
            .order_by(PriceItemRow.ordinal)
        )
    ).all()
    return [
        PriceLine(
            item_code=r.item_code,
            designation=r.designation,
            unit=r.unit,
            quantity=r.quantity,
            unit_price=r.unit_price,
            amount=r.amount,
            currency=r.currency,
            page_no=r.page_no,
            amount_check=r.amount_check,
        )
        for r in rows
    ]
