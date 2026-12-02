"""Tables des avenants et de leurs modifications."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from contract_rag.core.db import Base

PENDING, VALIDATED, REJECTED = "pending", "validated", "rejected"


class Amendment(Base):
    __tablename__ = "amendments"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=sql_text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    base_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    number: Mapped[str | None] = mapped_column(String(32))
    base_reference: Mapped[str | None] = mapped_column(String(255))
    base_reference_quote: Mapped[str | None] = mapped_column(Text)
    signed_date: Mapped[date | None] = mapped_column(Date)
    effective_date: Mapped[date | None] = mapped_column(Date)
    effective_rule: Mapped[str | None] = mapped_column(String(255))
    link_status: Mapped[str] = mapped_column(String(16), server_default=PENDING)
    link_method: Mapped[str | None] = mapped_column(String(32))
    link_confidence: Mapped[float | None] = mapped_column(Float)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AmendmentChange(Base):
    __tablename__ = "amendment_changes"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=sql_text("gen_random_uuid()")
    )
    amendment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amendments.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    change_type: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(String(16))
    target_article_ref: Mapped[str | None] = mapped_column(String(32))
    clause_title: Mapped[str] = mapped_column(Text)
    after_text: Mapped[str] = mapped_column(Text)
    quote: Mapped[str] = mapped_column(Text)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("chunks.id", ondelete="SET NULL"))
    page_no: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float] = mapped_column(Float)
    provenance: Mapped[str] = mapped_column(String(16))
    amount_delta: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    new_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    amount_basis: Mapped[str | None] = mapped_column(String(4))
    currency: Mapped[str | None] = mapped_column(String(3))
    duration_delta_days: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    new_duration_days: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    duration_approx: Mapped[bool] = mapped_column(Boolean, server_default=sql_text("false"))
    status: Mapped[str] = mapped_column(String(16), server_default=PENDING)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
