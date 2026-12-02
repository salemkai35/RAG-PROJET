import psycopg
import pytest
from alembic import command

from contract_rag.cli import _alembic_config

pytestmark = pytest.mark.integration

EXPECTED = {
    "users",
    "groups",
    "user_groups",
    "projects",
    "companies",
    "contracts",
    "documents",
    "acl_entries",
    "audit_log",
    "document_pages",
    "document_parses",
    "chunks",
    "ingestion_events",
    "price_items",
    "extracted_fields",
    "reports",
    "amendments",
    "amendment_changes",
}


def _tables(url: str) -> set[str]:
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {r[0] for r in rows} - {"alembic_version"}


def test_upgrade_downgrade_upgrade(database_url: str) -> None:
    assert _tables(database_url) == EXPECTED
    cfg = _alembic_config()
    command.downgrade(cfg, "base")
    assert _tables(database_url) == set()
    command.upgrade(cfg, "head")
    assert _tables(database_url) == EXPECTED


def test_acl_grant_unique_with_nulls(database_url: str) -> None:
    with psycopg.connect(database_url) as conn:
        pid = conn.execute(
            "INSERT INTO projects (code, name) VALUES ('P1', 'Projet') RETURNING id"
        ).fetchone()[0]  # type: ignore[index]
        uid = conn.execute(
            "INSERT INTO users (email, display_name) VALUES ('u@x.dz', 'U') RETURNING id"
        ).fetchone()[0]  # type: ignore[index]
        insert = "INSERT INTO acl_entries (project_id, user_id, permission) VALUES (%s, %s, 'read')"
        conn.execute(insert, (pid, uid))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert, (pid, uid))


def test_acl_requires_exactly_one_target(database_url: str) -> None:
    with psycopg.connect(database_url) as conn:
        uid = conn.execute(
            "INSERT INTO users (email, display_name) VALUES ('u@x.dz', 'U') RETURNING id"
        ).fetchone()[0]  # type: ignore[index]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO acl_entries (user_id, permission) VALUES (%s, 'read')", (uid,)
            )


def test_email_must_be_lowercase(database_url: str) -> None:
    with psycopg.connect(database_url) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO users (email, display_name) VALUES ('U@X.dz', 'U')")
