"""Stockage des objets (documents) adressé par contenu."""

from contract_rag.storage.base import (
    IntegrityError,
    InvalidKey,
    ObjectNotFound,
    StorageBackend,
    StorageError,
    StoredObject,
)
from contract_rag.storage.factory import get_storage
from contract_rag.storage.local import LocalStorage

__all__ = [
    "IntegrityError",
    "InvalidKey",
    "LocalStorage",
    "ObjectNotFound",
    "StorageBackend",
    "StorageError",
    "StoredObject",
    "get_storage",
]
