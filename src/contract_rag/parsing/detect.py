"""Détection du format d'un document à partir de son contenu (jamais de l'extension)."""

from __future__ import annotations

import io
import zipfile

from contract_rag.parsing.types import DocumentFormat, ParsingError, UnsupportedFormat

MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024
"""Somme maximale des tailles décompressées déclarées d'une archive ZIP (protection zip-bomb)."""

MAX_ZIP_ENTRIES = 10_000
"""Nombre maximal d'entrées d'une archive ZIP."""

_PDF_SIGNATURE = b"%PDF-"
_ZIP_SIGNATURE = b"PK\x03\x04"


def detect_format(data: bytes) -> DocumentFormat:
    """Détermine le format (pdf, docx, xlsx) à partir des octets du fichier.

    Pour les archives ZIP, le fichier entier est nécessaire afin d'inspecter l'index.

    Raises:
        ParsingError: archive ZIP corrompue ou suspecte (zip-bomb).
        UnsupportedFormat: format non reconnu.
    """
    if _PDF_SIGNATURE in data[:1024]:  # la spec PDF tolère quelques octets avant l'en-tête
        return "pdf"
    if data.startswith(_ZIP_SIGNATURE):
        return _detect_zip(data)
    raise UnsupportedFormat("Format de fichier non pris en charge (PDF, DOCX ou XLSX attendu).")


def _detect_zip(data: bytes) -> DocumentFormat:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ParsingError(
                    f"Archive refusée : trop d'entrées ({len(infos)} > {MAX_ZIP_ENTRIES})."
                )
            total = sum(info.file_size for info in infos)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ParsingError(
                    f"Archive refusée : taille décompressée déclarée excessive ({total} octets)."
                )
            names = {info.filename for info in infos}
    except zipfile.BadZipFile as exc:
        raise ParsingError("Archive ZIP corrompue.") from exc
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    raise UnsupportedFormat("Archive ZIP inconnue (ni DOCX ni XLSX).")
