"""Contrôles d'exploitation : configuration de production et intégrité du stockage."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from alembic.script import ScriptDirectory
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from contract_rag.ai.base import ProviderNotAllowed
from contract_rag.ai.guards import check_url_allowed
from contract_rag.auth.models import User, UserRole
from contract_rag.core.config import Settings
from contract_rag.documents.models import Document
from contract_rag.reporting.models import Report
from contract_rag.storage.base import IntegrityError, ObjectNotFound, StorageBackend, StorageError

Level = Literal["ok", "warning", "error"]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    level: Level
    detail: str


@dataclass
class StorageReport:
    checked: int = 0
    missing: list[str] = field(default_factory=list)
    corrupted: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.corrupted


def static_checks(settings: Settings) -> list[Check]:
    """Contrôles sans accès réseau ni base."""
    out: list[Check] = []
    out.append(
        Check("environnement", "ok" if settings.is_prod else "warning", f"CRAG_ENV={settings.env}")
    )
    for name, secret in (
        ("secret jeton d'identité", settings.identity_token_secret),
        ("secret liens de téléchargement", settings.download_url_secret),
    ):
        out.append(Check(name, "ok" if secret else "error", "présent" if secret else "absent"))
    out.append(
        Check(
            "fournisseurs externes",
            "error"
            if settings.allow_external_providers and settings.is_prod
            else ("warning" if settings.allow_external_providers else "ok"),
            f"CRAG_ALLOW_EXTERNAL_PROVIDERS={settings.allow_external_providers}",
        )
    )
    for label, provider, url in (
        ("LLM", settings.llm_provider, settings.llm_base_url),
        ("embeddings", settings.embedding_provider, settings.embedding_base_url),
        ("reranker", settings.rerank_provider, settings.rerank_base_url),
        ("OCR", settings.ocr_provider, settings.ocr_base_url),
    ):
        if provider == "none":
            out.append(Check(f"fournisseur {label}", "warning", "non configuré"))
            continue
        try:
            check_url_allowed(url or "", settings)
            out.append(Check(f"fournisseur {label}", "ok", urlsplit(url or "").netloc))
        except ProviderNotAllowed as exc:
            out.append(Check(f"fournisseur {label}", "error", str(exc)))
    if settings.embedding_provider != "none" and settings.embedding_dim is None:
        out.append(Check("dimension des embeddings", "error", "CRAG_EMBEDDING_DIM non défini"))
    root = settings.storage_root
    writable = root.is_dir() and os.access(root, os.W_OK)
    out.append(Check("stockage", "ok" if writable else "error", str(root)))
    if settings.is_prod and not settings.public_url.startswith("https://"):
        out.append(Check("URL publique", "warning", "CRAG_PUBLIC_URL devrait être en https://"))
    return out


async def database_checks(
    session: AsyncSession, settings: Settings, script: ScriptDirectory
) -> list[Check]:
    out: list[Check] = []
    current = await session.scalar(text("SELECT version_num FROM alembic_version"))
    head = script.get_current_head()
    out.append(
        Check(
            "migrations",
            "ok" if current == head else "error",
            f"base {current}, attendu {head}",
        )
    )
    has_queue = await session.scalar(
        text("SELECT to_regclass('public.procrastinate_jobs') IS NOT NULL")
    )
    out.append(Check("file de tâches", "ok" if has_queue else "error", "schéma Procrastinate"))
    dim = await session.scalar(
        text(
            "SELECT atttypmod FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        )
    )
    if settings.embedding_dim is not None and dim is not None and dim != settings.embedding_dim:
        out.append(
            Check(
                "dimension des embeddings",
                "error",
                f"colonne vector({dim}) ≠ CRAG_EMBEDDING_DIM={settings.embedding_dim}",
            )
        )
    admins = await session.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN, User.is_active)
    )
    if not admins and not settings.bootstrap_admins:
        out.append(Check("administrateur", "error", "aucun admin ni CRAG_BOOTSTRAP_ADMIN_EMAILS"))
    else:
        out.append(Check("administrateur", "ok", f"{admins or 0} admin(s) actif(s)"))
    return out


async def verify_storage(session: AsyncSession, storage: StorageBackend) -> StorageReport:
    """Chaque document et rapport référencé en base existe et a la bonne empreinte SHA-256."""
    report = StorageReport()
    keys = [
        (f"document {d.original_filename}", d.storage_key)
        for d in (await session.scalars(select(Document))).all()
    ]
    keys += [
        (f"rapport {r.filename}", r.storage_key)
        for r in (await session.scalars(select(Report))).all()
    ]
    for label, key in keys:
        report.checked += 1
        try:
            async for _ in storage.iter_bytes(key):  # l'empreinte est recalculée en lecture
                pass
        except ObjectNotFound:
            report.missing.append(label)
        except IntegrityError:
            report.corrupted.append(label)
        except StorageError:
            report.corrupted.append(label)
    return report
