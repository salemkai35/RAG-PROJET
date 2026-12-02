"""Fixtures d'intégration PostgreSQL.

Base de test :
- ``CRAG_TEST_DATABASE_URL`` (URL superuser,
  ex. ``postgresql://postgres:pw@localhost:5432/postgres``), ou
- à défaut, un serveur jetable ``pgserver`` s'il est installé
  (``uv run --with pgserver pytest``) ; sinon les tests sont ignorés.

Chaque test reçoit une base neuve, migrée par Alembic (``upgrade head``).
"""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit

import psycopg
import pytest
from alembic import command

from contract_rag.cli import _alembic_config
from contract_rag.core import config as config_module
from contract_rag.core import db as db_module

SECRET = "t" * 48


@pytest.fixture(scope="session")
def admin_url() -> Iterator[str]:
    url = os.environ.get("CRAG_TEST_DATABASE_URL")
    if url:
        yield url
        return
    try:
        import pgserver  # type: ignore[import-not-found]
    except ImportError:
        pytest.skip("PostgreSQL de test indisponible (CRAG_TEST_DATABASE_URL ou pgserver)")
    datadir = tempfile.mkdtemp(prefix="crag-pg-")
    server = pgserver.get_server(datadir, cleanup_mode="delete")
    yield server.get_uri()
    server.cleanup()


def _with_db(url: str, dbname: str) -> str:
    return urlsplit(url)._replace(path=f"/{dbname}").geturl()


@pytest.fixture
def database_url(admin_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Base neuve migrée ; configure l'application pour l'utiliser."""
    name = f"crag_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = _with_db(admin_url, name)
    monkeypatch.setenv("CRAG_ENV", "test")
    monkeypatch.setenv("CRAG_DATABASE_URL", url)
    monkeypatch.setenv("CRAG_IDENTITY_TOKEN_SECRET", SECRET)
    monkeypatch.setenv("CRAG_BOOTSTRAP_ADMIN_EMAILS", "admin@iap.test")
    config_module.get_settings.cache_clear()
    command.upgrade(_alembic_config(), "head")
    try:
        yield url
    finally:
        config_module.get_settings.cache_clear()
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
async def engine_reset(database_url: str) -> AsyncIterator[None]:
    await db_module.dispose_engine()
    yield
    await db_module.dispose_engine()
