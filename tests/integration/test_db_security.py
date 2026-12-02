"""Droits PostgreSQL de production reproduits : migrations par ``rag_owner`` (non
superutilisateur), application par ``rag_app`` ; journal d'audit non modifiable ; stockage
vérifié.

Ce test crée des rôles au niveau du serveur : il ne s'exécute que sur le serveur jetable
``pgserver`` (ou si ``CRAG_TEST_ALLOW_ROLES=1``).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from urllib.parse import urlsplit

import psycopg
import pytest
from alembic import command

from contract_rag.cli import _alembic_config
from contract_rag.core import config as config_module

pytestmark = pytest.mark.integration

# Même configuration que docker/postgres/init/01-init.sh (sans mots de passe : serveur local).
INIT_SQL = """
ALTER SCHEMA public OWNER TO rag_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO rag_app;
"""


def _url(base: str, user: str, db: str) -> str:
    parts = urlsplit(base)
    netloc = f"{user}@{parts.hostname}:{parts.port}"
    return parts._replace(netloc=netloc, path=f"/{db}").geturl()


@pytest.fixture
def prod_like(admin_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, str]]:
    if not os.environ.get("CRAG_TEST_ALLOW_ROLES") and os.environ.get("CRAG_TEST_DATABASE_URL"):
        pytest.skip("création de rôles non autorisée sur ce serveur de test")
    db = f"crag_sec_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        for role in ("rag_owner", "rag_app"):
            # Noms de rôles constants (pas d'entrée externe).
            statement = (
                f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') "  # noqa: S608
                f"THEN CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE; END IF; END $$"
            )
            conn.execute(statement)
        conn.execute(f'CREATE DATABASE "{db}" OWNER rag_owner')
    with psycopg.connect(
        _url(admin_url, urlsplit(admin_url).username or "postgres", db), autocommit=True
    ) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(INIT_SQL)
    owner_url, app_url = _url(admin_url, "rag_owner", db), _url(admin_url, "rag_app", db)
    monkeypatch.setenv("CRAG_DATABASE_URL", owner_url)
    config_module.get_settings.cache_clear()
    command.upgrade(_alembic_config(), "head")  # migrations exécutées par le propriétaire
    try:
        yield owner_url, app_url
    finally:
        config_module.get_settings.cache_clear()
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')


def test_application_role_privileges(prod_like: tuple[str, str]) -> None:
    _, app_url = prod_like
    with psycopg.connect(app_url, autocommit=True) as conn:
        uid = conn.execute(
            "INSERT INTO users (email, display_name) VALUES ('a@iap.test', 'A') RETURNING id"
        ).fetchone()
        assert uid is not None
        conn.execute(
            "INSERT INTO audit_log (action, outcome, details) VALUES ('test', 'success', '{}')"
        )
        assert conn.execute("SELECT count(*) FROM audit_log").fetchone() == (1,)
        for statement in (
            "UPDATE audit_log SET action = 'falsifié'",
            "DELETE FROM audit_log",
            "TRUNCATE audit_log",
            "CREATE TABLE intrus (id int)",
            "DROP TABLE documents",
            "ALTER TABLE users ADD COLUMN x int",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
        conn.execute("UPDATE users SET display_name = 'B' WHERE id = %s", uid)


def test_migrations_run_as_non_superuser_owner(prod_like: tuple[str, str]) -> None:
    owner_url, _ = prod_like
    with psycopg.connect(owner_url) as conn:
        row = conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()
        assert row == (False,)
        tables = conn.execute(
            "SELECT count(*) FROM pg_tables "
            "WHERE schemaname = 'public' AND tableowner = 'rag_owner'"
        ).fetchone()
        assert tables is not None and tables[0] >= 15
