"""Import en masse d'un dossier (chargement initial des ~200 documents)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from contract_rag.auth.models import User, UserGroup
from contract_rag.auth.principal import CurrentUser
from contract_rag.core.config import Settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.documents.models import DocumentKind, Project
from contract_rag.ingestion import tasks
from contract_rag.ingestion.service import IngestError, receive_document
from contract_rag.storage.factory import get_storage

logger = logging.getLogger(__name__)

EXTENSIONS = frozenset({".pdf", ".docx", ".xlsx"})
_READ_SIZE = 1024 * 1024


@dataclass
class BulkReport:
    created: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # extensions non importées
    not_enqueued: list[str] = field(default_factory=list)


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as fh:
        while chunk := fh.read(_READ_SIZE):
            yield chunk


async def _load_actor(email: str) -> CurrentUser:
    async with get_sessionmaker()() as s:
        user = await s.scalar(select(User).where(User.email == email.strip().lower()))
        if user is None or not user.is_active:
            raise SystemExit(f"utilisateur inconnu ou inactif : {email}")
        groups = frozenset(
            (await s.scalars(select(UserGroup.group_id).where(UserGroup.user_id == user.id))).all()
        )
        principal = CurrentUser(user.id, user.email, user.display_name, user.role, groups)
    if not principal.can_write:
        raise SystemExit("l'import exige le rôle admin ou gestionnaire")
    return principal


async def import_directory(
    directory: Path,
    *,
    project_code: str,
    actor_email: str,
    settings: Settings,
    kind: DocumentKind = DocumentKind.AUTRE,
    enqueue: bool = True,
) -> BulkReport:
    """Importe les PDF/DOCX du dossier (non récursif, ordre alphabétique) au nom d'un
    utilisateur admin ou gestionnaire."""
    actor = await _load_actor(actor_email)
    storage = get_storage(settings)
    report = BulkReport()
    async with get_sessionmaker()() as s:
        project_id = await s.scalar(select(Project.id).where(Project.code == project_code))
    if project_id is None:
        raise SystemExit(f"projet inconnu : {project_code}")

    files = await asyncio.to_thread(lambda: sorted(p for p in directory.iterdir() if p.is_file()))
    for path in files:
        if path.suffix.lower() not in EXTENSIONS:
            report.skipped.append(path.name)
            continue
        async with get_sessionmaker()() as s:
            try:
                result = await receive_document(
                    s,
                    storage,
                    actor,
                    project_id=project_id,
                    content=_file_chunks(path),
                    filename=path.name,
                    kind=kind,
                    max_bytes=settings.max_upload_mb * 1024 * 1024,
                )
            except IngestError as exc:
                report.rejected.append((path.name, exc.message))
                continue
        if result.duplicate:
            report.duplicates.append(path.name)
            continue
        report.created.append(path.name)
        if enqueue and not await tasks.enqueue_document(
            result.document.id, priority=tasks.PRIORITY_BULK
        ):
            report.not_enqueued.append(path.name)
    return report
