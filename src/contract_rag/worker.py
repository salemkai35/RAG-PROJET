"""Application Procrastinate (file de tâches PostgreSQL).

Lancement : ``procrastinate --app=contract_rag.worker.app worker``

Files prévues (cf. architecture §11) : ingest, ocr, embed, analysis, reports, maintenance.
Les tâches métier sont ajoutées à partir du lot 2.
"""

from __future__ import annotations

import logging
from typing import Any

from procrastinate import App, PsycopgConnector
from psycopg_pool import AsyncConnectionPool

from contract_rag.core.config import get_settings

QUEUES = ("ingest", "ocr", "embed", "analysis", "reports", "maintenance")

logger = logging.getLogger(__name__)


def _pool_factory(**kwargs: Any) -> AsyncConnectionPool:
    # Appelée à l'ouverture de l'application : importer ce module ne lit pas la configuration.
    return AsyncConnectionPool(conninfo=get_settings().psycopg_conninfo(), **kwargs)


app = App(
    connector=PsycopgConnector(pool_factory=_pool_factory),
    import_paths=["contract_rag.ingestion.tasks"],
)


@app.task(queue="maintenance", name="maintenance.ping")
async def ping() -> str:
    """Tâche témoin : vérifie la chaîne API → file → worker."""
    logger.info("ping reçu")
    return "pong"
