"""Tables de l'ingestion : pages, résultat du parsing, passages indexés, historique des étapes."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy import (
    text as sql_text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from contract_rag.core.db import Base, str_enum


class Stage(enum.StrEnum):
    PARSING = "parsing"
    OCR = "ocr"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"


class EventStatus(enum.StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RESET = "reset"  # réindexation forcée : invalide les étapes précédentes


class DocumentPage(Base):
    __tablename__ = "document_pages"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    page_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    char_count: Mapped[int] = mapped_column(Integer)
    image_coverage: Mapped[float] = mapped_column(Float)
    needs_ocr: Mapped[bool] = mapped_column(Boolean, server_default=sql_text("false"))
    ocr_engine: Mapped[str | None] = mapped_column(String(128))
    ocr_confidence: Mapped[float | None] = mapped_column(Float)
    # "native" (texte du PDF) ou "ocr" (lot 4).
    extraction: Mapped[str] = mapped_column(String(16), server_default="native")


class DocumentParse(Base):
    """Résultat du parsing conservé : permet de reprendre au découpage sans re-parser."""

    __tablename__ = "document_parses"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    format: Mapped[str] = mapped_column(String(16))
    parser_version: Mapped[str] = mapped_column(String(32))
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChunkRow(Base):
    """Passage indexé : plein texte (``tsv``, généré par PostgreSQL) et vecteur (``embedding``)."""

    __tablename__ = "chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=sql_text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    chunk_type: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    section_path: Mapped[str] = mapped_column(Text, server_default="")
    article_ref: Mapped[str | None] = mapped_column(String(32))
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    token_estimate: Mapped[int] = mapped_column(Integer)
    # Textes sans accents ; ``tsv`` en est dérivé (titre pondéré A, passage pondéré D).
    search_meta: Mapped[str] = mapped_column(Text, server_default="")
    search_text: Mapped[str] = mapped_column(Text, server_default="")
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('french'::regconfig, search_meta), 'A') || "
            "setweight(to_tsvector('french'::regconfig, search_text), 'D')",
            persisted=True,
        ),
        deferred=True,
    )
    # Dimension fixée par la migration 0003 (CRAG_EMBEDDING_DIM).
    embedding: Mapped[list[float] | None] = mapped_column(Vector(), deferred=True)
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_chunks_document_ordinal"),
        Index("ix_chunks_document_id", "document_id"),
    )


class IngestionEvent(Base):
    __tablename__ = "ingestion_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    stage: Mapped[Stage] = mapped_column(str_enum(Stage, "ingestion_stage"))
    status: Mapped[EventStatus] = mapped_column(str_enum(EventStatus, "ingestion_event_status"))
    attempt: Mapped[int] = mapped_column(Integer, server_default="1")
    detail: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_ingestion_events_document_ts", "document_id", "ts"),)


class PriceItemRow(Base):
    """Poste d'un bordereau de prix extrait d'un tableau (montants en Decimal)."""

    __tablename__ = "price_items"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=sql_text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    table_index: Mapped[int] = mapped_column(Integer)
    page_no: Mapped[int | None] = mapped_column(Integer)
    item_code: Mapped[str | None] = mapped_column(String(64))
    designation: Mapped[str] = mapped_column(Text)
    unit: Mapped[str | None] = mapped_column(String(32))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    amount_check: Mapped[str] = mapped_column(String(16))
    raw: Mapped[list[str]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_price_items_document_ordinal"),
        Index("ix_price_items_document_id", "document_id"),
    )
