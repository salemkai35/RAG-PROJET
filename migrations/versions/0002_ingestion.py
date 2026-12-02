"""Ingestion : pages, résultat du parsing, passages, historique des étapes.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fk_doc(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["document_id"],
        ["documents.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_document_id_documents",
    )


def upgrade() -> None:
    op.create_table(
        "document_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("image_coverage", sa.Float(), nullable=False),
        sa.Column("needs_ocr", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("extraction", sa.String(16), server_default="native", nullable=False),
        sa.PrimaryKeyConstraint("document_id", "page_no", name="pk_document_pages"),
        _fk_doc("document_pages"),
        sa.CheckConstraint("page_no >= 1", name="page_positive"),
        sa.CheckConstraint("extraction IN ('native', 'ocr')", name="extraction"),
    )

    op.create_table(
        "document_parses",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("format", sa.String(16), nullable=False),
        sa.Column("parser_version", sa.String(32), nullable=False),
        sa.Column("blocks", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("document_id", name="pk_document_parses"),
        _fk_doc("document_parses"),
    )

    op.create_table(
        "chunks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("chunk_type", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("section_path", sa.Text(), server_default="", nullable=False),
        sa.Column("article_ref", sa.String(32), nullable=True),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        _fk_doc("chunks"),
        sa.UniqueConstraint("document_id", "ordinal", name="uq_chunks_document_ordinal"),
        sa.CheckConstraint("chunk_type IN ('text', 'table')", name="chunk_type"),
        sa.CheckConstraint("length(content) > 0", name="content_not_empty"),
    )
    op.create_index("ix_chunks_document_id", "chunks", ["document_id"])

    op.create_table(
        "ingestion_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_events"),
        _fk_doc("ingestion_events"),
        sa.CheckConstraint("stage IN ('parsing', 'chunking')", name="ingestion_stage"),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'reset')", name="ingestion_event_status"
        ),
    )
    op.create_index("ix_ingestion_events_document_ts", "ingestion_events", ["document_id", "ts"])


def downgrade() -> None:
    for table in ("ingestion_events", "chunks", "document_parses", "document_pages"):
        op.drop_table(table)
