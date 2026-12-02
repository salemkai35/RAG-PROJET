"""Point d'entrée FastAPI."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from contract_rag import __version__
from contract_rag.api import amendments, compare, documents, extraction, health, search, v1
from contract_rag.core.config import Settings, get_settings
from contract_rag.core.db import dispose_engine
from contract_rag.core.logging import configure_logging, request_id_var
from contract_rag.worker import app as worker_app

logger = logging.getLogger("contract_rag.access")


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    configure_logging(s.log_level)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # File de tâches ouverte pendant la vie de l'API (mise en file des imports).
        async with worker_app.open_async():
            yield
        await dispose_engine()

    docs = None if s.is_prod else "/docs"
    app = FastAPI(
        title="Contract RAG",
        version=__version__,
        lifespan=lifespan,
        docs_url=docs,
        redoc_url=None,
        openapi_url=None if s.is_prod else "/openapi.json",
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        # En-têtes de sécurité (Nginx les pose aussi ; utiles si l'API est jointe directement).
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith(("/v1/", "/dl/")):
            response.headers.setdefault("Cache-Control", "no-store")
        logger.info(
            "requête",
            extra={
                "request_id": rid,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )
        return response

    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(v1.admin)
    app.include_router(documents.router)
    app.include_router(search.router)
    app.include_router(extraction.router)
    app.include_router(compare.router)
    app.include_router(compare.downloads)
    app.include_router(amendments.router)
    return app


def __getattr__(name: str) -> FastAPI:
    # ``uvicorn contract_rag.main:app`` : l'application est construite à la demande,
    # ce qui permet d'importer le module (tests) sans configuration complète.
    if name == "app":
        return create_app()
    raise AttributeError(name)
