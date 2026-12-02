"""Tests du stockage local adressé par contenu."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from contract_rag.storage import (
    InvalidKey,
    LocalStorage,
    ObjectNotFound,
    StorageError,
)


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for p in parts:
        yield p


async def _read_all(storage: LocalStorage, key: str, chunk_size: int = 4) -> bytes:
    return b"".join([c async for c in storage.iter_bytes(key, chunk_size)])


async def test_put_exists_stat_iter(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    data = b"contrat de test " * 10
    obj = await storage.put_bytes(data)
    assert obj.sha256 == hashlib.sha256(data).hexdigest()
    assert obj.key == obj.sha256
    assert obj.size == len(data)
    assert await storage.exists(obj.key)
    assert (await storage.stat(obj.key)) == obj
    assert (tmp_path / obj.key[:2] / obj.key[2:4] / obj.key).is_file()
    assert await _read_all(storage, obj.key) == data


async def test_put_stream_multiple_chunks(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    obj = await storage.put_stream(_chunks(b"abc", b"", b"def"))
    assert obj.sha256 == hashlib.sha256(b"abcdef").hexdigest()
    assert obj.size == 6


async def test_idempotent_and_no_tmp_left(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    first = await storage.put_bytes(b"identique")
    second = await storage.put_bytes(b"identique")
    assert first == second
    assert list((tmp_path / ".tmp").iterdir()) == []


async def test_max_bytes_exceeded(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    with pytest.raises(StorageError):
        await storage.put_stream(_chunks(b"12345", b"67890"), max_bytes=8)
    assert list((tmp_path / ".tmp").iterdir()) == []
    ok = await storage.put_stream(_chunks(b"12345"), max_bytes=5)
    assert ok.size == 5


@pytest.mark.parametrize(
    "key",
    ["../etc/passwd", "A" * 64, "a" * 63, "a" * 65, "", "g" * 64, "../" + "a" * 61],
)
async def test_invalid_keys(tmp_path: Path, key: str) -> None:
    storage = LocalStorage(tmp_path)
    with pytest.raises(InvalidKey):
        await storage.exists(key)
    with pytest.raises(InvalidKey):
        await storage.stat(key)
    with pytest.raises(InvalidKey):
        await storage.delete(key)
    with pytest.raises(InvalidKey):
        _ = [c async for c in storage.iter_bytes(key)]


async def test_delete(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    obj = await storage.put_bytes(b"a supprimer")
    await storage.delete(obj.key)
    assert not await storage.exists(obj.key)
    with pytest.raises(ObjectNotFound):
        await storage.delete(obj.key)
    with pytest.raises(ObjectNotFound):
        await storage.stat(obj.key)
    with pytest.raises(ObjectNotFound):
        _ = [c async for c in storage.iter_bytes(obj.key)]
