"""Réception d'un document : droits, stockage, doublons, format, enregistrement, audit.

Utilisé par l'API (import unitaire) et par la CLI (import en masse) : mêmes contrôles.
La mise en file est faite APRÈS la validation de la transaction ; si elle échoue,
la tâche périodique ``maintenance.requeue_stale`` rattrape le document.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterable
from dataclasses import dataclass
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.audit.service import record
from contract_rag.auth.acl import can_access_document, can_access_project
from contract_rag.auth.principal import CurrentUser
from contract_rag.documents.models import Contract, Document, DocumentKind, DocumentStatus
from contract_rag.parsing.detect import detect_format
from contract_rag.parsing.types import ParsingError, UnsupportedFormat
from contract_rag.storage.base import StorageBackend, StorageError

logger = logging.getLogger(__name__)

_MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_SUPPORTED = frozenset(_MIME)


class IngestError(Exception):
    """Erreur métier d'import, avec un code HTTP indicatif."""

    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Forbidden(IngestError):
    status_code = 403


class TooLarge(IngestError):
    status_code = 413


class Unsupported(IngestError):
    status_code = 415


class Invalid(IngestError):
    status_code = 422


class DuplicateHidden(IngestError):
    """Doublon d'un document que l'utilisateur ne peut pas voir : on n'en révèle rien."""

    status_code = 409


@dataclass(frozen=True, slots=True)
class UploadResult:
    document: Document
    duplicate: bool


def safe_filename(name: str | None) -> str:
    base = PurePath((name or "").replace("\\", "/")).name.strip()
    cleaned = "".join(ch for ch in base if ch.isprintable())[:255]
    return cleaned or "document"


async def _read_all(storage: StorageBackend, key: str) -> bytes:
    return b"".join([c async for c in storage.iter_bytes(key)])


async def _delete_if_orphan(session: AsyncSession, storage: StorageBackend, sha256: str) -> None:
    used = await session.scalar(select(Document.id).where(Document.sha256 == sha256).limit(1))
    if used is None:
        try:
            await storage.delete(sha256)
        except StorageError:
            logger.warning("objet orphelin non supprimé", extra={"sha256": sha256})


async def receive_document(
    session: AsyncSession,
    storage: StorageBackend,
    user: CurrentUser,
    *,
    project_id: uuid.UUID,
    content: AsyncIterable[bytes],
    filename: str | None,
    kind: DocumentKind = DocumentKind.AUTRE,
    title: str | None = None,
    contract_id: uuid.UUID | None = None,
    max_bytes: int,
) -> UploadResult:
    """Enregistre le document (statut ``received``). La transaction est validée ici."""
    if not await can_access_project(session, user, project_id, write=True):
        raise Forbidden("droit d'écriture requis sur le projet")
    if contract_id is not None:
        contract = await session.get(Contract, contract_id)
        if contract is None or contract.project_id != project_id:
            raise Invalid("contrat inconnu ou rattaché à un autre projet")

    try:
        stored = await storage.put_stream(content, max_bytes=max_bytes)
    except StorageError as exc:
        raise TooLarge(f"fichier trop volumineux (max {max_bytes // (1024 * 1024)} Mo)") from exc
    if stored.size == 0:
        await _delete_if_orphan(session, storage, stored.sha256)
        raise Invalid("fichier vide")

    existing = await session.scalar(select(Document).where(Document.sha256 == stored.sha256))
    if existing is not None:
        if not await can_access_document(session, user, existing.id):
            raise DuplicateHidden("ce fichier est déjà présent dans la base")
        record(
            session,
            user=user,
            action="document.duplicate",
            resource_type="document",
            resource_id=existing.id,
            details={"filename": safe_filename(filename)},
        )
        await session.commit()
        return UploadResult(existing, duplicate=True)

    try:
        fmt = detect_format(await _read_all(storage, stored.key))
    except (UnsupportedFormat, ParsingError) as exc:
        await _delete_if_orphan(session, storage, stored.sha256)
        raise Unsupported(f"format non pris en charge : {exc}") from exc
    if fmt not in _SUPPORTED:
        await _delete_if_orphan(session, storage, stored.sha256)
        raise Unsupported(f"format non pris en charge : {fmt}")

    name = safe_filename(filename)
    doc = Document(
        project_id=project_id,
        contract_id=contract_id,
        kind=kind,
        title=(title or PurePath(name).stem)[:512],
        original_filename=name,
        mime_type=_MIME[fmt],
        size_bytes=stored.size,
        sha256=stored.sha256,
        storage_key=stored.key,
        status=DocumentStatus.RECEIVED,
        created_by=user.id,
    )
    session.add(doc)
    try:
        await session.flush()
    except IntegrityError:
        # Envoi concurrent du même fichier : l'autre transaction a gagné.
        await session.rollback()
        winner = await session.scalar(select(Document).where(Document.sha256 == stored.sha256))
        if winner is None:
            raise
        return UploadResult(winner, duplicate=True)
    record(
        session,
        user=user,
        action="document.upload",
        resource_type="document",
        resource_id=doc.id,
        details={"filename": name, "format": fmt, "size": stored.size, "sha256": stored.sha256},
    )
    await session.commit()
    return UploadResult(doc, duplicate=False)
