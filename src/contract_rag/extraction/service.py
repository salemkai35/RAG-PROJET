"""Extraction des champs d'un document : règles, puis LLM pour les manques, puis calculs.

Fusion : pour chaque champ, la valeur retenue (``is_selected``) est le candidat de plus
forte confiance (à égalité : explicite avant déduit, puis ordre du document). Les décisions
humaines (validée, corrigée, rejetée) ne sont jamais écrasées par une nouvelle extraction ;
une valeur rejetée n'est pas reproposée.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from contract_rag.ai.base import LLMProvider
from contract_rag.documents.models import Document, DocumentKind
from contract_rag.extraction.llm import extract_with_llm
from contract_rag.extraction.models import HUMAN_REVIEWED, ExtractedField, ReviewStatus
from contract_rag.extraction.rules import extract_rules
from contract_rag.extraction.schema import CATALOG, Candidate, ChunkInput, FieldName
from contract_rag.ingestion.models import ChunkRow

logger = logging.getLogger(__name__)

_CENT = Decimal("0.01")
_MAX_ALTERNATIVES = 3  # candidats conservés par champ (le retenu + alternatives)
_PROVENANCE_RANK = {"explicit": 0, "deduced": 1, "computed": 2}
# Champs sans objet pour un avenant (ils décrivent le marché de base).
_NOT_FOR_AMENDMENTS = {FieldName.CONTRACT_NUMBER}
# Champs que l'on ne demande pas au LLM (calculés ou couverts par les règles).
_LLM_EXCLUDED = {FieldName.AMOUNT_TTC}


@dataclass
class ExtractionReport:
    document_id: uuid.UUID
    selected: dict[str, str] = field(default_factory=dict)  # champ → valeur retenue
    llm_fields: list[str] = field(default_factory=list)  # champs demandés au LLM
    warnings: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def choose_best(candidates: list[Candidate], order: dict[uuid.UUID | None, int]) -> list[Candidate]:
    """Candidats d'UN champ, du meilleur au moins bon (sans doublon de valeur)."""
    ranked = sorted(
        candidates,
        key=lambda c: (
            -c.confidence,
            _PROVENANCE_RANK.get(c.provenance, 9),
            order.get(c.chunk_id, 10**6),
        ),
    )
    seen: set[str] = set()
    unique: list[Candidate] = []
    for cand in ranked:
        key = _norm(cand.value_text) if cand.value_num is None else str(cand.value_num.normalize())
        if key not in seen:
            seen.add(key)
            unique.append(cand)
    return unique


def computed_candidates(best: dict[FieldName, Candidate]) -> tuple[list[Candidate], list[str]]:
    """Valeurs calculées en Python (jamais par le LLM) et contrôles de cohérence."""
    out: list[Candidate] = []
    warnings: list[str] = []
    ht, vat, ttc = (
        best.get(FieldName.AMOUNT_HT),
        best.get(FieldName.VAT_RATE),
        best.get(FieldName.AMOUNT_TTC),
    )
    if ht and vat and ht.value_num is not None and vat.value_num is not None:
        expected = (ht.value_num * (1 + vat.value_num / 100)).quantize(_CENT, ROUND_HALF_UP)
        if ttc is None:
            out.append(
                Candidate(
                    field=FieldName.AMOUNT_TTC,
                    value_text=f"{expected}",
                    provenance="computed",
                    confidence=round(min(ht.confidence, vat.confidence), 3),
                    chunk_id=None,
                    quote=f"Calculé : montant HT {ht.value_num} × (1 + {vat.value_num} %)",
                    extractor="computed-v1",
                    value_num=expected,
                    unit=ht.unit,
                )
            )
        elif ttc.value_num is not None and abs(ttc.value_num - expected) > _CENT:
            warnings.append(
                f"incohérence : TTC écrit {ttc.value_num} ≠ HT × (1 + TVA) = {expected}"
            )
    return out, warnings


async def extract_document_fields(
    sessionmaker: async_sessionmaker[AsyncSession],
    document_id: uuid.UUID,
    *,
    llm: LLMProvider | None,
) -> ExtractionReport:
    report = ExtractionReport(document_id)
    async with sessionmaker() as s:
        doc = await s.get(Document, document_id)
        if doc is None:
            report.warnings.append("document introuvable")
            return report
        rows = (
            await s.scalars(
                select(ChunkRow)
                .where(ChunkRow.document_id == document_id)
                .order_by(ChunkRow.ordinal)
            )
        ).all()
        reviewed = (
            await s.scalars(
                select(ExtractedField).where(
                    ExtractedField.document_id == document_id,
                    ExtractedField.status.in_(HUMAN_REVIEWED),
                )
            )
        ).all()
    chunks = [
        ChunkInput(r.id, r.content, r.section_path, r.article_ref, r.page_start, doc.title)
        for r in rows
    ]
    meta = {r.id: r for r in rows}
    order: dict[uuid.UUID | None, int] = {r.id: r.ordinal for r in rows}

    candidates = extract_rules(chunks)
    excluded = _NOT_FOR_AMENDMENTS if doc.kind is DocumentKind.AVENANT else set()
    found = {c.field for c in candidates}
    missing = [
        f for f in CATALOG if f not in found and f not in excluded and f not in _LLM_EXCLUDED
    ]
    if llm is not None and missing and chunks:
        report.llm_fields = [f.value for f in missing]
        candidates += await extract_with_llm(llm, chunks, missing)

    by_field: dict[FieldName, list[Candidate]] = {}
    for cand in candidates:
        if cand.field in excluded:
            continue
        by_field.setdefault(cand.field, []).append(cand)

    locked = {r.field for r in reviewed if r.status != ReviewStatus.REJECTED and r.is_selected}
    rejected = {
        (r.field, _norm(r.value_text)) for r in reviewed if r.status == ReviewStatus.REJECTED
    }
    ranked: dict[FieldName, list[Candidate]] = {}
    for fld, cands in by_field.items():
        kept = [
            c for c in choose_best(cands, order) if (fld.value, _norm(c.value_text)) not in rejected
        ]
        if kept:
            ranked[fld] = kept[:_MAX_ALTERNATIVES]
    extra, warnings = computed_candidates({f: c[0] for f, c in ranked.items()})
    report.warnings.extend(warnings)
    for cand in extra:
        ranked.setdefault(cand.field, []).append(cand)

    async with sessionmaker() as s:
        await s.execute(
            delete(ExtractedField).where(
                ExtractedField.document_id == document_id,
                ExtractedField.status == ReviewStatus.PENDING,
            )
        )
        for fld, cands in ranked.items():
            for rank, cand in enumerate(cands):
                chunk = meta.get(cand.chunk_id) if cand.chunk_id else None
                selected = rank == 0 and fld.value not in locked
                s.add(
                    ExtractedField(
                        document_id=document_id,
                        field=fld.value,
                        value_text=cand.value_text[:2000],
                        value_num=cand.value_num,
                        value_date=cand.value_date,
                        unit=cand.unit,
                        provenance=cand.provenance,
                        confidence=max(0.0, min(1.0, cand.confidence)),
                        extractor=cand.extractor,
                        chunk_id=chunk.id if chunk else None,
                        page_no=chunk.page_start if chunk else None,
                        article_ref=chunk.article_ref if chunk else None,
                        quote=cand.quote[:2000],
                        is_selected=selected,
                    )
                )
                if selected:
                    report.selected[fld.value] = cand.value_text
        await s.commit()
    logger.info(
        "extraction terminée",
        extra={"document_id": str(document_id), "fields": len(report.selected)},
    )
    return report
