"""Filtres SQL sur les valeurs extraites (recherche transversale, Q/R filtrées)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, and_, case, exists

from contract_rag.documents.models import Document
from contract_rag.extraction.models import ExtractedField, ReviewStatus
from contract_rag.extraction.schema import FieldName
from contract_rag.search.schemas import FactFilters

_DAYS_PER_UNIT = {
    "jours": 1,
    "jour": 1,
    "semaines": 7,
    "semaine": 7,
    "mois": 30,
    "ans": 365,
    "an": 365,
}


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fact(
    field: FieldName, condition: ColumnElement[bool], validated_only: bool
) -> ColumnElement[bool]:
    clauses: list[ColumnElement[bool]] = [
        ExtractedField.document_id == Document.id,
        ExtractedField.field == field.value,
        ExtractedField.is_selected.is_(True),
        ExtractedField.status != ReviewStatus.REJECTED,
        condition,
    ]
    if validated_only:
        clauses.append(ExtractedField.status.in_((ReviewStatus.VALIDATED, ReviewStatus.CORRECTED)))
    return exists().where(and_(*clauses))


def duration_days_expr() -> Any:
    whens = [
        (ExtractedField.unit == unit, ExtractedField.value_num * n)
        for unit, n in _DAYS_PER_UNIT.items()
    ]
    return case(*whens, else_=None)


def fact_clauses(facts: FactFilters | None) -> list[ColumnElement[bool]]:
    """Conditions à appliquer à une requête portant sur ``documents``."""
    if facts is None:
        return []
    v = facts.validated_only
    out: list[ColumnElement[bool]] = []
    if facts.contractor:
        pattern = f"%{_like_escape(facts.contractor.strip())}%"
        out.append(
            _fact(FieldName.CONTRACTOR, ExtractedField.value_text.ilike(pattern, escape="\\"), v)
        )
    if facts.contract_number:
        pattern = f"%{_like_escape(facts.contract_number.strip())}%"
        out.append(
            _fact(
                FieldName.CONTRACT_NUMBER, ExtractedField.value_text.ilike(pattern, escape="\\"), v
            )
        )
    if facts.amount_ht_min is not None:
        out.append(_fact(FieldName.AMOUNT_HT, ExtractedField.value_num >= facts.amount_ht_min, v))
    if facts.amount_ht_max is not None:
        out.append(_fact(FieldName.AMOUNT_HT, ExtractedField.value_num <= facts.amount_ht_max, v))
    if facts.signed_from is not None:
        out.append(_fact(FieldName.SIGNED_DATE, ExtractedField.value_date >= facts.signed_from, v))
    if facts.signed_to is not None:
        out.append(_fact(FieldName.SIGNED_DATE, ExtractedField.value_date <= facts.signed_to, v))
    days = duration_days_expr()
    if facts.duration_days_max is not None:
        out.append(_fact(FieldName.DURATION, days <= facts.duration_days_max, v))
    if facts.duration_days_min is not None:
        out.append(_fact(FieldName.DURATION, days >= facts.duration_days_min, v))
    return out
