"""Fabrique du backend de stockage."""

from __future__ import annotations

from contract_rag.core.config import Settings
from contract_rag.storage.base import StorageBackend
from contract_rag.storage.local import LocalStorage


def get_storage(settings: Settings) -> StorageBackend:
    """Renvoie le backend de stockage configuré (local sur ``storage_root``)."""
    return LocalStorage(settings.storage_root)
