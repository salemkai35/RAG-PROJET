"""Contrat commun des backends de stockage."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from typing import Protocol

DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB


class StorageError(Exception):
    """Erreur générique de stockage."""


class ObjectNotFound(StorageError):
    """L'objet demandé n'existe pas."""


class InvalidKey(StorageError):
    """Clé d'objet invalide (format incorrect, tentative de traversée de chemin...)."""


class IntegrityError(StorageError):
    """Le contenu stocké ne correspond pas à son empreinte SHA-256."""


@dataclass(frozen=True, slots=True)
class StoredObject:
    """Référence d'un objet stocké : la clé est l'empreinte SHA-256 du contenu."""

    key: str
    sha256: str
    size: int


class StorageBackend(Protocol):
    """Interface d'un backend de stockage adressé par contenu."""

    async def put_stream(
        self, chunks: AsyncIterable[bytes], *, max_bytes: int | None = None
    ) -> StoredObject:
        """Stocke un flux ; lève ``StorageError`` si ``max_bytes`` est dépassé."""
        ...

    async def put_bytes(self, data: bytes) -> StoredObject:
        """Stocke un contenu déjà en mémoire."""
        ...

    async def exists(self, key: str) -> bool:
        """Indique si l'objet existe."""
        ...

    async def stat(self, key: str) -> StoredObject:
        """Renvoie les métadonnées de l'objet (``ObjectNotFound`` si absent)."""
        ...

    def iter_bytes(self, key: str, chunk_size: int = DEFAULT_CHUNK_SIZE) -> AsyncIterator[bytes]:
        """Lit l'objet par blocs."""
        ...

    async def delete(self, key: str) -> None:
        """Supprime l'objet (``ObjectNotFound`` si absent)."""
        ...
