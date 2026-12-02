"""Stockage local sur disque, adressé par contenu (clé = SHA-256 hexadécimal)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
from typing import BinaryIO

from contract_rag.storage.base import (
    DEFAULT_CHUNK_SIZE,
    IntegrityError,
    InvalidKey,
    ObjectNotFound,
    StorageError,
    StoredObject,
)

_KEY_RE = re.compile(r"[0-9a-f]{64}")
_TMP_DIRNAME = ".tmp"


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
        raise InvalidKey("Clé invalide : SHA-256 hexadécimal minuscule (64 caractères) attendu")
    return key


def _safe_unlink(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


class LocalStorage:
    """Backend sur système de fichiers : ``root/ab/cd/<sha256>``."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    def _path(self, key: str) -> Path:
        _validate_key(key)
        return self._root / key[:2] / key[2:4] / key

    # --- Écriture ------------------------------------------------------------
    def _open_tmp(self) -> tuple[Path, BinaryIO]:
        tmp_dir = self._root / _TMP_DIRNAME
        tmp_dir.mkdir(parents=True, exist_ok=True)
        path = tmp_dir / uuid.uuid4().hex
        return path, path.open("wb")

    def _finalize(self, tmp: Path, handle: BinaryIO, digest: str, size: int) -> StoredObject:
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        final = self._path(digest)
        if final.is_file():
            _safe_unlink(tmp)
            return StoredObject(key=digest, sha256=digest, size=final.stat().st_size)
        final.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            tmp.chmod(0o440)
        try:
            os.replace(tmp, final)
        except OSError as exc:
            if final.is_file():  # course avec une écriture concurrente identique
                _safe_unlink(tmp)
                return StoredObject(key=digest, sha256=digest, size=final.stat().st_size)
            raise StorageError("Échec de l'écriture de l'objet") from exc
        return StoredObject(key=digest, sha256=digest, size=size)

    async def put_stream(
        self, chunks: AsyncIterable[bytes], *, max_bytes: int | None = None
    ) -> StoredObject:
        try:
            tmp, handle = await asyncio.to_thread(self._open_tmp)
        except OSError as exc:
            raise StorageError("Impossible de créer le fichier temporaire") from exc
        hasher = hashlib.sha256()
        size = 0
        try:
            async for chunk in chunks:
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise StorageError(f"Taille maximale dépassée ({max_bytes} octets)")
                hasher.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
            return await asyncio.to_thread(self._finalize, tmp, handle, hasher.hexdigest(), size)
        except BaseException:
            await asyncio.to_thread(self._discard, tmp, handle)
            raise

    @staticmethod
    def _discard(tmp: Path, handle: BinaryIO) -> None:
        with contextlib.suppress(OSError):
            handle.close()
        _safe_unlink(tmp)

    async def put_bytes(self, data: bytes) -> StoredObject:
        async def _one() -> AsyncIterator[bytes]:
            yield data

        return await self.put_stream(_one())

    # --- Lecture -------------------------------------------------------------
    async def exists(self, key: str) -> bool:
        path = self._path(key)
        return await asyncio.to_thread(path.is_file)

    async def stat(self, key: str) -> StoredObject:
        path = self._path(key)

        def _stat() -> int:
            try:
                return path.stat().st_size
            except FileNotFoundError as exc:
                raise ObjectNotFound("Objet introuvable") from exc

        size = await asyncio.to_thread(_stat)
        return StoredObject(key=key, sha256=key, size=size)

    async def iter_bytes(
        self, key: str, chunk_size: int = DEFAULT_CHUNK_SIZE
    ) -> AsyncIterator[bytes]:
        if chunk_size <= 0:
            raise ValueError("chunk_size doit être strictement positif")
        path = self._path(key)

        def _open() -> BinaryIO:
            try:
                return path.open("rb")
            except FileNotFoundError as exc:
                raise ObjectNotFound("Objet introuvable") from exc

        handle = await asyncio.to_thread(_open)
        hasher = hashlib.sha256()
        try:
            while True:
                chunk = await asyncio.to_thread(handle.read, chunk_size)
                if not chunk:
                    break
                hasher.update(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(handle.close)
        if hasher.hexdigest() != key:
            raise IntegrityError("Le contenu stocké ne correspond pas à son empreinte")

    async def delete(self, key: str) -> None:
        path = self._path(key)

        def _delete() -> None:
            try:
                try:
                    path.chmod(0o600)
                except FileNotFoundError:
                    raise
                except OSError:
                    pass
                path.unlink()
            except FileNotFoundError as exc:
                raise ObjectNotFound("Objet introuvable") from exc

        await asyncio.to_thread(_delete)
