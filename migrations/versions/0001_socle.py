"""Socle : identité, ACL, projets, contrats, documents, audit.

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID_PK = dict(server_default=sa.text("gen_random_uuid()"), nullable=False)
NOW = sa.text("now()")
# Rôle applicatif « rag_app » : créé par docker/postgres/init (absent en test : ignoré).


def _ts(name: str = "created_at", nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=NOW if not nullable else None,
        nullable=nullable,
    )


def _check_in(column: str, values: tuple[str, ...], name: str) -> sa.CheckConstraint:
    listed = ", ".join(f"'{v}'" for v in values)
    return sa.CheckConstraint(f"{column} IN ({listed})", name=name)


def upgrade() -> None:
    # Extensions (vector, unaccent) : créées par docker/postgres/init en superuser.
    # Le socle n'en dépend pas ; les migrations des lots 2-3 vérifieront leur présence.

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), server_default="lecteur", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _ts(),
        _ts("last_seen_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("external_id", name="uq_users_external_id"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("email = lower(email)", name="email_lowercase"),
        _check_in("role", ("admin", "gestionnaire", "lecteur"), "user_role"),
    )

    op.create_table(
        "groups",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        _ts(),
        sa.PrimaryKeyConstraint("id", name="pk_groups"),
        sa.UniqueConstraint("name", name="uq_groups_name"),
    )

    op.create_table(
        "user_groups",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "group_id", name="pk_user_groups"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="CASCADE", name="fk_user_groups_user_id_users"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"], ["groups.id"], ondelete="CASCADE", name="fk_user_groups_group_id_groups"
        ),
    )
    op.create_index("ix_user_groups_group_id", "user_groups", ["group_id"])

    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        _ts(),
        sa.PrimaryKeyConstraint("id", name="pk_projects"),
        sa.UniqueConstraint("code", name="uq_projects_code"),
    )

    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("normalized_name", sa.String(255), nullable=False),
        sa.Column("registration_id", sa.String(64), nullable=True),
        _ts(),
        sa.PrimaryKeyConstraint("id", name="pk_companies"),
        sa.UniqueConstraint("normalized_name", name="uq_companies_normalized_name"),
    )

    op.create_table(
        "contracts",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(128), nullable=False),
        sa.Column("object", sa.Text(), server_default="", nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("signed_date", sa.Date(), nullable=True),
        _ts(),
        sa.PrimaryKeyConstraint("id", name="pk_contracts"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="RESTRICT",
            name="fk_contracts_project_id_projects",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            ondelete="SET NULL",
            name="fk_contracts_company_id_companies",
        ),
        sa.UniqueConstraint("project_id", "number", name="uq_contracts_project_number"),
        sa.CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_iso"),
    )

    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("original_filename", sa.String(512), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(128), nullable=False),
        sa.Column("version_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("previous_version_id", sa.Uuid(), nullable=True),
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("status", sa.String(32), server_default="received", nullable=False),
        sa.Column("failed_stage", sa.String(32), nullable=True),
        sa.Column("status_detail", sa.Text(), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _ts(),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="RESTRICT",
            name="fk_documents_project_id_projects",
        ),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contracts.id"],
            ondelete="SET NULL",
            name="fk_documents_contract_id_contracts",
        ),
        sa.ForeignKeyConstraint(
            ["previous_version_id"],
            ["documents.id"],
            ondelete="SET NULL",
            name="fk_documents_previous_version_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], ondelete="SET NULL", name="fk_documents_created_by_users"
        ),
        sa.UniqueConstraint("sha256", name="uq_documents_sha256"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        sa.CheckConstraint("size_bytes >= 0", name="size_positive"),
        sa.CheckConstraint("version_no >= 1", name="version_positive"),
        _check_in(
            "kind",
            (
                "contrat",
                "avenant",
                "annexe",
                "bordereau",
                "cahier_charges",
                "proces_verbal",
                "autre",
            ),
            "document_kind",
        ),
        _check_in(
            "status",
            ("received", "parsing", "ocr", "chunking", "embedding", "indexed", "failed"),
            "document_status",
        ),
    )
    op.create_index("ix_documents_project_id", "documents", ["project_id"])
    op.create_index("ix_documents_contract_id", "documents", ["contract_id"])
    op.create_index("ix_documents_status", "documents", ["status"])

    op.create_table(
        "acl_entries",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("group_id", sa.Uuid(), nullable=True),
        sa.Column("permission", sa.String(32), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _ts(),
        sa.PrimaryKeyConstraint("id", name="pk_acl_entries"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
            name="fk_acl_entries_project_id_projects",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
            name="fk_acl_entries_document_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="CASCADE", name="fk_acl_entries_user_id_users"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"], ["groups.id"], ondelete="CASCADE", name="fk_acl_entries_group_id_groups"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            ondelete="SET NULL",
            name="fk_acl_entries_created_by_users",
        ),
        sa.CheckConstraint("(project_id IS NULL) <> (document_id IS NULL)", name="one_target"),
        sa.CheckConstraint("(user_id IS NULL) <> (group_id IS NULL)", name="one_principal"),
        _check_in("permission", ("read", "write"), "acl_permission"),
    )
    for col in ("project_id", "document_id", "user_id", "group_id"):
        op.create_index(f"ix_acl_entries_{col}", "acl_entries", [col])
    # PostgreSQL ≥ 15 : un même droit ne peut être accordé deux fois.
    op.execute(
        "ALTER TABLE acl_entries ADD CONSTRAINT uq_acl_entries_grant UNIQUE NULLS NOT DISTINCT "
        "(project_id, document_id, user_id, group_id, permission)"
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_email", sa.String(320), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(64), nullable=True),
        sa.Column("resource_id", sa.String(128), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("client_ip", sa.String(64), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
        _check_in("outcome", ("success", "denied", "error"), "audit_outcome"),
    )
    op.create_index("ix_audit_log_ts", "audit_log", ["ts"])
    op.create_index("ix_audit_log_user_id", "audit_log", ["user_id"])
    op.create_index("ix_audit_log_resource", "audit_log", ["resource_type", "resource_id"])

    # Journal en ajout seul pour le rôle applicatif (les privilèges par défaut lui
    # accordent UPDATE/DELETE sur toutes les tables : on les retire ici).
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_app') THEN
            REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM rag_app;
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for table in (
        "audit_log",
        "acl_entries",
        "documents",
        "contracts",
        "companies",
        "projects",
        "user_groups",
        "groups",
        "users",
    ):
        op.drop_table(table)
