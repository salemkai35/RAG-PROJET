"""Sondes de santé : ``/health`` (vivacité, sans dépendance) et ``/ready`` (DB + stockage)."""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.core.config import Settings, get_settings
from contract_rag.core.db import get_session

router = APIRouter(tags=["santé"])
logger = logging.getLogger(__name__)


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(
    response: Response,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    checks: dict[str, str] = {}
    try:
        await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        logger.exception("base de données indisponible")
        checks["database"] = "error"
    root = settings.storage_root
    checks["storage"] = "ok" if root.is_dir() and os.access(root, os.W_OK) else "error"
    if any(v != "ok" for v in checks.values()):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return checks
