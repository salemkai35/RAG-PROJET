"""Avenants (rattachement validable), modifications de clauses, classement des documents.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REVIEW = "('pending', 'validated', 'rejected')"


def upgrade() -> None:
    # Origine du type de document : saisi par l'utilisateur ou déterminé automatiquement.
    op.add_column(
        "documents", sa.Column("kind_source", sa.String(8), server_default="user", nullable=False)
    )
    op.add_column("documents", sa.Column("kind_confidence", sa.Float(), nullable=True))
    op.create_check_constraint("kind_source", "documents", "kind_source IN ('user', 'auto')")

    op.create_table(
        "amendments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("base_document_id", sa.Uuid(), nullable=True),
        sa.Column("number", sa.String(32), nullable=True),
        sa.Column("base_reference", sa.String(255), nullable=True),
        sa.Column("base_reference_quote", sa.Text(), nullable=True),
        sa.Column("signed_date", sa.Date(), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("effective_rule", sa.String(255), nullable=True),
        sa.Column("link_status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("link_method", sa.String(32), nullable=True),
        sa.Column("link_confidence", sa.Float(), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_amendments"),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], ondelete="CASCADE",
            name="fk_amendments_document_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["base_document_id"], ["documents.id"], ondelete="SET NULL",
            name="fk_amendments_base_document_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"], ["users.id"], ondelete="SET NULL",
            name="fk_amendments_reviewed_by_users",
        ),
        sa.UniqueConstraint("document_id", name="uq_amendments_document_id"),
        sa.CheckConstraint(f"link_status IN {_REVIEW}", name="link_status"),
        sa.CheckConstraint("base_document_id IS NULL OR base_document_id <> document_id", name="not_self"),
    )
    op.create_index("ix_amendments_base_document_id", "amendments", ["base_document_id"])

    op.create_table(
        "amendment_changes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("amendment_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("topic", sa.String(16), nullable=False),
        sa.Column("target_article_ref", sa.String(32), nullable=True),
        sa.Column("clause_title", sa.Text(), nullable=False),
        sa.Column("after_text", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("chunk_id", sa.Uuid(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("provenance", sa.String(16), nullable=False),
        sa.Column("amount_delta", sa.Numeric(18, 2), nullable=True),
        sa.Column("new_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("amount_basis", sa.String(4), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("duration_delta_days", sa.Numeric(10, 2), nullable=True),
        sa.Column("new_duration_days", sa.Numeric(10, 2), nullable=True),
        sa.Column("duration_approx", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_amendment_changes"),
        sa.ForeignKeyConstraint(
            ["amendment_id"], ["amendments.id"], ondelete="CASCADE",
            name="fk_amendment_changes_amendment_id_amendments",
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"], ["chunks.id"], ondelete="SET NULL",
            name="fk_amendment_changes_chunk_id_chunks",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"], ["users.id"], ondelete="SET NULL",
            name="fk_amendment_changes_reviewed_by_users",
        ),
        sa.CheckConstraint("change_type IN ('modified', 'added', 'deleted')", name="change_type"),
        sa.CheckConstraint(f"status IN {_REVIEW}", name="review_status"),
        sa.CheckConstraint("amount_basis IS NULL OR amount_basis IN ('HT', 'TTC')", name="basis"),
    )
    op.create_index("ix_amendment_changes_amendment_id", "amendment_changes", ["amendment_id"])


def downgrade() -> None:
    op.drop_table("amendment_changes")
    op.drop_table("amendments")
    op.drop_constraint(op.f("ck_documents_kind_source"), "documents", type_="check")
    op.drop_column("documents", "kind_confidence")
    op.drop_column("documents", "kind_source")
