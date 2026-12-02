"""OCR (confiance par page) et lignes de bordereaux de prix.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STAGES_OLD = "stage IN ('parsing', 'chunking', 'embedding')"
_STAGES_NEW = "stage IN ('parsing', 'ocr', 'chunking', 'embedding')"


def upgrade() -> None:
    op.add_column("document_pages", sa.Column("ocr_engine", sa.String(128), nullable=True))
    op.add_column("document_pages", sa.Column("ocr_confidence", sa.Float(), nullable=True))

    op.drop_constraint(
        op.f("ck_ingestion_events_ingestion_stage"), "ingestion_events", type_="check"
    )
    op.create_check_constraint("ingestion_stage", "ingestion_events", _STAGES_NEW)

    op.create_table(
        "price_items",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("table_index", sa.Integer(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("item_code", sa.String(64), nullable=True),
        sa.Column("designation", sa.Text(), nullable=False),
        sa.Column("unit", sa.String(32), nullable=True),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=True),
        sa.Column("unit_price", sa.Numeric(18, 2), nullable=True),
        sa.Column("amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("amount_check", sa.String(16), nullable=False),
        sa.Column("raw", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_items"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
            name="fk_price_items_document_id_documents",
        ),
        sa.UniqueConstraint("document_id", "ordinal", name="uq_price_items_document_ordinal"),
        sa.CheckConstraint("amount_check IN ('ok', 'mismatch', 'incomplete')", name="amount_check"),
        sa.CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_iso"),
    )
    op.create_index("ix_price_items_document_id", "price_items", ["document_id"])


def downgrade() -> None:
    op.drop_table("price_items")
    op.execute("DELETE FROM ingestion_events WHERE stage = 'ocr'")
    op.drop_constraint(
        op.f("ck_ingestion_events_ingestion_stage"), "ingestion_events", type_="check"
    )
    op.create_check_constraint("ingestion_stage", "ingestion_events", _STAGES_OLD)
    op.drop_column("document_pages", "ocr_confidence")
    op.drop_column("document_pages", "ocr_engine")
