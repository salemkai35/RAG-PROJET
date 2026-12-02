"""Analyse après indexation : classement, extraction, avenants (rattachement, modifications).

Le rattachement d'un avenant à son marché et chaque modification sont PROPOSÉS ; ils ne
comptent dans l'état consolidé qu'après validation humaine. Une nouvelle analyse ne touche
jamais aux éléments déjà validés ou rejetés.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from contract_rag.ai.base import LLMProvider
from contract_rag.amendments.classify import classify_document
from contract_rag.amendments.models import PENDING, Amendment, AmendmentChange
from contract_rag.amendments.parse import parse_amendment
from contract_rag.amendments.types import AmendmentRecord, BaseFacts, ChangeRecord
from contract_rag.comparison.data import load_facts, to_ref
from contract_rag.comparison.units import duration_to_days
from contract_rag.documents.models import Document, DocumentKind, DocumentStatus
from contract_rag.extraction.models import ExtractedField, ReviewStatus
from contract_rag.extraction.schema import ChunkInput, FieldName
from contract_rag.extraction.service import extract_document_fields
from contract_rag.ingestion.models import ChunkRow, PriceItemRow

logger = logging.getLogger(__name__)
_REF_CLEAN = re.compile(r"[\s°º]+")


@dataclass
class AnalysisReport:
    document_id: uuid.UUID
    kind: str | None = None
    fields: int = 0
    amendment_id: uuid.UUID | None = None
    base_document_id: uuid.UUID | None = None
    changes: int = 0
    warnings: list[str] = field(default_factory=list)


def _norm_ref(ref: str) -> str:
    return _REF_CLEAN.sub("", ref).lower().strip(".,;:")


async def _chunks(s: AsyncSession, doc: Document) -> tuple[list[ChunkRow], list[ChunkInput]]:
    rows = list(
        (
            await s.scalars(
                select(ChunkRow).where(ChunkRow.document_id == doc.id).order_by(ChunkRow.ordinal)
            )
        ).all()
    )
    inputs = [
        ChunkInput(r.id, r.content, r.section_path, r.article_ref, r.page_start, doc.title)
        for r in rows
    ]
    return rows, inputs


async def classify(sm: async_sessionmaker[AsyncSession], document_id: uuid.UUID) -> str | None:
    """Fixe le type si l'utilisateur ne l'a pas précisé (type « autre » ou déjà automatique)."""
    async with sm() as s:
        doc = await s.get(Document, document_id)
        if doc is None:
            return None
        if doc.kind_source == "user" and doc.kind is not DocumentKind.AUTRE:
            return doc.kind.value
        _, inputs = await _chunks(s, doc)
        has_prices = bool(
            await s.scalar(select(exists().where(PriceItemRow.document_id == doc.id)))
        )
        result = classify_document(
            doc.title, doc.original_filename, inputs, has_price_table=has_prices
        )
        doc.kind = DocumentKind(result.kind)
        doc.kind_source = "auto"
        doc.kind_confidence = result.confidence
        await s.commit()
        return result.kind


async def find_base_candidates(
    s: AsyncSession, avenant: Document, reference: str
) -> list[tuple[uuid.UUID, str]]:
    """Documents du même projet dont le n° de marché extrait (ou le titre) correspond."""
    target = _norm_ref(reference)
    if not target:
        return []
    by_number = (
        await s.execute(
            select(ExtractedField.document_id, ExtractedField.value_text)
            .join(Document, Document.id == ExtractedField.document_id)
            .where(
                Document.project_id == avenant.project_id,
                Document.id != avenant.id,
                Document.kind != DocumentKind.AVENANT,
                Document.is_current.is_(True),
                ExtractedField.field == FieldName.CONTRACT_NUMBER.value,
                ExtractedField.is_selected.is_(True),
                ExtractedField.status != ReviewStatus.REJECTED,
            )
        )
    ).all()
    found = [
        (doc_id, "contract_number") for doc_id, value in by_number if _norm_ref(value) == target
    ]
    if found:
        return found
    docs = (
        await s.scalars(
            select(Document).where(
                Document.project_id == avenant.project_id,
                Document.id != avenant.id,
                Document.kind != DocumentKind.AVENANT,
                Document.is_current.is_(True),
            )
        )
    ).all()
    return [
        (d.id, "title")
        for d in docs
        if target in _norm_ref(d.title) or target in _norm_ref(d.original_filename)
    ]


async def analyze_amendment(
    sm: async_sessionmaker[AsyncSession], document_id: uuid.UUID, report: AnalysisReport
) -> None:
    async with sm() as s:
        doc = await s.get(Document, document_id)
        if doc is None or doc.kind is not DocumentKind.AVENANT:
            return
        rows, inputs = await _chunks(s, doc)
        info = parse_amendment(inputs)
        page_of = {r.id: r.page_start for r in rows}
        amendment = await s.scalar(select(Amendment).where(Amendment.document_id == doc.id))
        if amendment is None:
            amendment = Amendment(document_id=doc.id)
            s.add(amendment)
        amendment.number = info.number
        amendment.base_reference = (info.base_reference or "")[:255] or None
        amendment.base_reference_quote = info.base_reference_quote
        amendment.signed_date = info.signed_date
        amendment.effective_date = info.effective_date
        amendment.effective_rule = (info.effective_rule or "")[:255] or None
        if amendment.link_status == PENDING:
            amendment.base_document_id = None
            amendment.link_method = amendment.link_confidence = None
            if info.base_reference:
                candidates = await find_base_candidates(s, doc, info.base_reference)
                if len(candidates) == 1:
                    amendment.base_document_id, amendment.link_method = candidates[0]
                    amendment.link_confidence = (
                        0.9 if candidates[0][1] == "contract_number" else 0.7
                    )
                elif candidates:
                    report.warnings.append(
                        f"{len(candidates)} marchés correspondent à « {info.base_reference} » : "
                        "rattachement à choisir manuellement"
                    )
                else:
                    report.warnings.append(f"marché « {info.base_reference} » introuvable")
            else:
                report.warnings.append("n° du marché modifié non trouvé dans l'avenant")
        await s.flush()
        await s.execute(
            delete(AmendmentChange).where(
                AmendmentChange.amendment_id == amendment.id, AmendmentChange.status == PENDING
            )
        )
        kept = (
            await s.scalars(
                select(AmendmentChange.ordinal).where(AmendmentChange.amendment_id == amendment.id)
            )
        ).all()
        next_ordinal = (max(kept) + 1) if kept else 0
        for change in info.changes:
            s.add(
                AmendmentChange(
                    amendment_id=amendment.id,
                    ordinal=next_ordinal,
                    change_type=change.change_type,
                    topic=change.topic,
                    target_article_ref=change.target_article_ref,
                    clause_title=change.clause_title[:500],
                    after_text=change.after_text[:8000],
                    quote=change.quote[:2000],
                    chunk_id=change.chunk_id,
                    page_no=page_of.get(change.chunk_id) if change.chunk_id else None,
                    confidence=max(0.0, min(1.0, change.confidence)),
                    provenance=change.provenance,
                    amount_delta=change.amount_delta,
                    new_amount=change.new_amount,
                    amount_basis=change.amount_basis,
                    currency=change.currency,
                    duration_delta_days=change.duration_delta_days,
                    new_duration_days=change.new_duration_days,
                    duration_approx=change.duration_approx,
                )
            )
            next_ordinal += 1
        await s.commit()
        report.amendment_id = amendment.id
        report.base_document_id = amendment.base_document_id
        report.changes = len(info.changes)


async def run_analysis(
    sm: async_sessionmaker[AsyncSession], document_id: uuid.UUID, *, llm: LLMProvider | None
) -> AnalysisReport:
    """Classement → extraction des champs → analyse d'avenant (si c'en est un)."""
    report = AnalysisReport(document_id)
    async with sm() as s:
        doc = await s.get(Document, document_id)
        if doc is None or doc.status is not DocumentStatus.INDEXED:
            report.warnings.append("document absent ou non indexé")
            return report
    report.kind = await classify(sm, document_id)
    extraction = await extract_document_fields(sm, document_id, llm=llm)
    report.fields = len(extraction.selected)
    report.warnings.extend(extraction.warnings)
    await analyze_amendment(sm, document_id, report)
    logger.info(
        "analyse terminée",
        extra={"document_id": str(document_id), "kind": report.kind, "changes": report.changes},
    )
    return report


# --- Données pour l'état consolidé ------------------------------------------------
async def load_base_facts(s: AsyncSession, base: Document) -> BaseFacts:
    facts = (await load_facts(s, [base.id]))[base.id]
    amount = facts.get(FieldName.AMOUNT_HT.value)
    duration = facts.get(FieldName.DURATION.value)
    signed = facts.get(FieldName.SIGNED_DATE.value)
    days, approx = (None, False)
    if duration is not None and duration.value_num is not None:
        days, approx = duration_to_days(duration.value_num, duration.unit)
    rows, _ = await _chunks(s, base)
    articles: dict[str, tuple[str, list[str]]] = {}
    for r in rows:
        if r.article_ref is None or r.chunk_type != "text":
            continue
        title = r.section_path.split(" > ")[-1] if r.section_path else f"Article {r.article_ref}"
        articles.setdefault(r.article_ref, (title, []))[1].append(r.content)
    return BaseFacts(
        document=to_ref(base),
        amount_ht=amount.value_num if amount else None,
        currency=amount.unit if amount else None,
        duration_days=days,
        duration_approx=approx,
        signed_date=signed.value_date if signed else None,
        articles=[(ref, t, "\n\n".join(parts)) for ref, (t, parts) in articles.items()],
    )


async def load_amendment_records(
    s: AsyncSession, base_id: uuid.UUID, visible_ids: set[uuid.UUID]
) -> list[AmendmentRecord]:
    """Avenants rattachés (non rejetés) à ``base_id`` et visibles par l'utilisateur."""
    rows = (
        await s.execute(
            select(Amendment, Document)
            .join(Document, Document.id == Amendment.document_id)
            .where(Amendment.base_document_id == base_id, Amendment.link_status != "rejected")
        )
    ).all()
    records = []
    for amendment, doc in rows:
        if doc.id not in visible_ids:
            continue
        changes = (
            await s.scalars(
                select(AmendmentChange)
                .where(
                    AmendmentChange.amendment_id == amendment.id,
                    AmendmentChange.status != "rejected",
                )
                .order_by(AmendmentChange.ordinal)
            )
        ).all()
        records.append(
            AmendmentRecord(
                amendment_id=amendment.id,
                document=to_ref(doc),
                number=amendment.number,
                signed_date=amendment.signed_date,
                effective_date=amendment.effective_date,
                link_validated=amendment.link_status == "validated",
                changes=[
                    ChangeRecord(
                        change_id=c.id,
                        change_type=c.change_type,  # type: ignore[arg-type]
                        topic=c.topic,  # type: ignore[arg-type]
                        target_article_ref=c.target_article_ref,
                        clause_title=c.clause_title,
                        after_text=c.after_text,
                        amount_delta=c.amount_delta,
                        new_amount=c.new_amount,
                        amount_basis=c.amount_basis,  # type: ignore[arg-type]
                        currency=c.currency,
                        duration_delta_days=c.duration_delta_days,
                        new_duration_days=c.new_duration_days,
                        duration_approx=c.duration_approx,
                        validated=c.status == "validated",
                        page_no=c.page_no,
                        quote=c.quote,
                    )
                    for c in changes
                ],
            )
        )
    return records


def as_decimal(value: str | None) -> Decimal | None:
    return Decimal(value) if value not in (None, "") else None
