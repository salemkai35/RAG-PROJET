"""Extraction structurée : valeurs de champs sourcées et validables.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "extracted_fields",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field", sa.String(48), nullable=False),
        sa.Column("value_text", sa.Text(), nullable=False),
        sa.Column("value_num", sa.Numeric(24, 6), nullable=True),
        sa.Column("value_date", sa.Date(), nullable=True),
        sa.Column("unit", sa.String(16), nullable=True),
        sa.Column("provenance", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("extractor", sa.String(128), nullable=False),
        sa.Column("chunk_id", sa.Uuid(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("article_ref", sa.String(32), nullable=True),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("is_selected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("original_value_text", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_extracted_fields"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
            name="fk_extracted_fields_document_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"], ["chunks.id"], ondelete="SET NULL", name="fk_extracted_fields_chunk_id_chunks"
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            ondelete="SET NULL",
            name="fk_extracted_fields_reviewed_by_users",
        ),
        sa.CheckConstraint(
            "provenance IN ('explicit', 'deduced', 'computed')", name="provenance"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'validated', 'rejected', 'corrected')", name="review_status"
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
    )
    op.create_index("ix_extracted_fields_document_id", "extracted_fields", ["document_id"])
    op.create_index("ix_extracted_fields_field_num", "extracted_fields", ["field", "value_num"])
    op.create_index("ix_extracted_fields_field_date", "extracted_fields", ["field", "value_date"])
    # Une seule valeur retenue par champ et par document.
    op.create_index(
        "uq_extracted_fields_selected",
        "extracted_fields",
        ["document_id", "field"],
        unique=True,
        postgresql_where=sa.text("is_selected"),
    )


def downgrade() -> None:
    op.drop_table("extracted_fields")
