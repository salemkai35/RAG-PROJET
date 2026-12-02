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
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg
import pytest
from alembic import command
from procrastinate.testing import InMemoryConnector

from contract_rag.cli import _alembic_config
from contract_rag.core import config as config_module
from contract_rag.core import db as db_module
from contract_rag.core.config import get_settings
from contract_rag.main import create_app
from contract_rag.worker import app as worker_app
from tests.fixtures.fake_contracts import ContractSpec, generate_corpus
from tests.integration.support import World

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
    monkeypatch.setenv("CRAG_DOWNLOAD_URL_SECRET", "u" * 48)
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


# --- Données d'ingestion partagées (lots 2 et suivants) ------------------------------
@pytest.fixture(scope="session")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[ContractSpec]]:
    out = tmp_path_factory.mktemp("corpus")
    return out, generate_corpus(out, n=20, seed=42)


@pytest.fixture
def queue() -> Iterator[InMemoryConnector]:
    connector = InMemoryConnector()
    with worker_app.replace_connector(connector):
        yield connector


@pytest.fixture
def env(database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setenv("CRAG_STORAGE_ROOT", str(storage))
    config_module.get_settings.cache_clear()


@pytest.fixture
async def world(env: None, engine_reset: None) -> World:
    w = World()
    await w.persist()
    return w


@pytest.fixture
async def client(world: World, queue: InMemoryConnector) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(get_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c
