"""Tests de la détection de format par signature."""

from __future__ import annotations

import io
import zipfile

import pytest

from contract_rag.parsing import detect
from contract_rag.parsing.detect import detect_format
from contract_rag.parsing.types import ParsingError, UnsupportedFormat


def _zip(names: list[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "<x/>")
    return buffer.getvalue()


def test_pdf() -> None:
    assert detect_format(b"%PDF-1.7\n...") == "pdf"


def test_docx() -> None:
    assert detect_format(_zip(["[Content_Types].xml", "word/document.xml"])) == "docx"


def test_xlsx() -> None:
    assert detect_format(_zip(["xl/workbook.xml"])) == "xlsx"


def test_zip_inconnu() -> None:
    with pytest.raises(UnsupportedFormat):
        detect_format(_zip(["readme.txt"]))


def test_format_inconnu() -> None:
    with pytest.raises(UnsupportedFormat):
        detect_format(b"hello world")


def test_zip_corrompu() -> None:
    with pytest.raises(ParsingError):
        detect_format(b"PK\x03\x04garbage")


def test_zip_trop_d_entrees(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect, "MAX_ZIP_ENTRIES", 2)
    with pytest.raises(ParsingError, match="entrées"):
        detect_format(_zip(["a", "b", "word/document.xml"]))


def test_zip_bomb_taille(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect, "MAX_UNCOMPRESSED_BYTES", 3)
    with pytest.raises(ParsingError, match="taille"):
        detect_format(_zip(["word/document.xml"]))
