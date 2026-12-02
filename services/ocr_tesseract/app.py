"""Service OCR Tesseract autonome (lot 4).

Contrat : ``POST /ocr`` multipart (``file`` = PNG/JPEG/TIFF, ``lang``)
-> ``{"text": str, "confidence": float | null}``. ``GET /health`` pour la supervision.

Ce module n'importe volontairement rien de ``contract_rag`` : il est construit et déployé
dans son propre conteneur. Aucun contenu de document n'est journalisé.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import threading
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

logger = logging.getLogger("ocr_tesseract")

# --------------------------------------------------------------------------- limites
MAX_BYTES = 20 * 1024 * 1024
MAX_DIMENSION = 10_000
MAX_PIXELS = MAX_DIMENSION * MAX_DIMENSION
TESSERACT_TIMEOUT_S = 60.0
QUEUE_TIMEOUT_S = 120.0
ALLOWED_LANGS: frozenset[str] = frozenset({"fra", "eng", "fra+eng"})
DEFAULT_LANG = "fra"
TESSERACT_CMD = os.environ.get("TESSERACT_CMD", "tesseract")

# Borne la protection de Pillow contre les « bombes de décompression » (par défaut ~179 Mpx).
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

# Signatures de fichier (octets magiques) des formats acceptés.
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_JPEG_SIG = b"\xff\xd8\xff"
_TIFF_SIGS = (b"II*\x00", b"MM\x00*")

# Un seul OCR simultané par worker : Tesseract est gourmand en CPU et en mémoire.
_OCR_SLOT = threading.BoundedSemaphore(1)

app = FastAPI(title="Service OCR Tesseract", docs_url=None, redoc_url=None, openapi_url=None)


class OCRResponse(BaseModel):
    """Réponse de ``POST /ocr``."""

    text: str
    confidence: float | None


# --------------------------------------------------------------------------- fonctions pures
def detect_image_kind(data: bytes) -> str | None:
    """Détermine le type réel d'après la signature : ``png``, ``jpeg``, ``tiff`` ou ``None``."""
    if data.startswith(_PNG_SIG):
        return "png"
    if data.startswith(_JPEG_SIG):
        return "jpeg"
    if data.startswith(_TIFF_SIGS):
        return "tiff"
    return None


def parse_tsv(tsv: str) -> tuple[str, float | None]:
    """Reconstitue le texte et la confiance moyenne à partir de la sortie ``tsv``.

    Colonnes Tesseract : ``level page block par line word left top width height conf text``.
    Seuls les mots (``level == 5``) sont lus. Les mots d'une même ligne sont séparés par une
    espace, les lignes par ``\\n`` et les paragraphes/blocs par une ligne vide.

    La confiance (0..1) est la moyenne des confiances des mots pondérée par leur longueur en
    caractères ; les mots de confiance négative (``-1``) sont ignorés. ``None`` s'il n'y a
    aucun mot exploitable.
    """
    parts: list[str] = []
    prev_par: tuple[str, str, str] | None = None
    prev_line: tuple[str, str, str, str] | None = None
    weighted = 0.0
    weight = 0
    for raw in tsv.splitlines():
        cols = raw.rstrip("\r").split("\t", 11)
        if len(cols) < 12 or cols[0] != "5":
            continue  # en-tête, ou niveaux page/bloc/paragraphe/ligne
        word = cols[11].strip()
        if not word:
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            conf = -1.0
        par = (cols[1], cols[2], cols[3])
        line = (cols[1], cols[2], cols[3], cols[4])
        if prev_line is None:
            pass
        elif par != prev_par:
            parts.append("\n\n")
        elif line != prev_line:
            parts.append("\n")
        else:
            parts.append(" ")
        parts.append(word)
        prev_par, prev_line = par, line
        if conf >= 0:
            weighted += min(conf, 100.0) * len(word)
            weight += len(word)
    text = "".join(parts)
    confidence = weighted / weight / 100.0 if weight else None
    return text, confidence


def build_command(lang: str) -> list[str]:
    """Construit la ligne de commande Tesseract (liste d'arguments, jamais de shell)."""
    return [
        TESSERACT_CMD,
        "stdin",  # à vérifier : image lue sur l'entrée standard (tesseract --help)
        "stdout",  # à vérifier : résultat écrit sur la sortie standard
        "-l",
        lang,
        "--psm",  # à vérifier
        "3",  # à vérifier : segmentation de page entièrement automatique
        "--oem",  # à vérifier
        "1",  # à vérifier : moteur LSTM seul
        "tsv",  # fichier de configuration « tsv » fourni avec Tesseract
    ]


def _subprocess_env() -> dict[str, str]:
    """Environnement minimal transmis à Tesseract."""
    env = {"OMP_THREAD_LIMIT": "1"}  # à vérifier : 1 thread OpenMP par processus Tesseract
    for key in ("PATH", "TESSDATA_PREFIX", "LANG"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _fail(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def validate_image(data: bytes) -> None:
    """Contrôle type réel, dimensions et nombre de pages ; lève ``HTTPException`` sinon."""
    if detect_image_kind(data) is None:
        raise _fail(415, "Type de fichier non pris en charge (PNG, JPEG ou TIFF attendu).")
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            frames = getattr(img, "n_frames", 1)
    except Image.DecompressionBombError as exc:
        raise _fail(413, "Image trop grande.") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise _fail(400, "Image illisible.") from exc
    if width > MAX_DIMENSION or height > MAX_DIMENSION or width * height > MAX_PIXELS:
        raise _fail(413, f"Dimensions maximales dépassées ({MAX_DIMENSION} px).")
    if frames > 1:
        raise _fail(400, "Image multi-pages non prise en charge (une page par requête).")


def run_tesseract(data: bytes, lang: str) -> str:
    """Exécute Tesseract (sans shell) et renvoie le TSV ; sérialisé par un sémaphore."""
    if not _OCR_SLOT.acquire(timeout=QUEUE_TIMEOUT_S):
        raise _fail(503, "Service OCR occupé, réessayer plus tard.")
    try:
        proc = subprocess.run(  # noqa: S603 - arguments fixes, aucun shell, lang en liste blanche
            build_command(lang),
            input=data,
            capture_output=True,
            timeout=TESSERACT_TIMEOUT_S,
            check=False,
            shell=False,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning("Tesseract : délai de %.0f s dépassé", TESSERACT_TIMEOUT_S)
        raise _fail(504, "Délai d'exécution de l'OCR dépassé.") from exc
    except FileNotFoundError as exc:
        logger.error("Binaire Tesseract introuvable")
        raise _fail(503, "Moteur OCR indisponible.") from exc
    except OSError as exc:
        logger.error("Tesseract : échec de lancement (%s)", type(exc).__name__)
        raise _fail(503, "Moteur OCR indisponible.") from exc
    finally:
        _OCR_SLOT.release()
    if proc.returncode != 0:
        # Pas de contenu de document dans le journal : code de retour seulement.
        logger.error("Tesseract : code de retour %s", proc.returncode)
        raise _fail(500, "Échec de l'OCR.")
    return proc.stdout.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- HTTP
@app.middleware("http")
async def limit_body_size(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Refuse tôt les requêtes dont l'en-tête Content-Length dépasse la taille permise."""
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BYTES + 64 * 1024:
        return JSONResponse({"detail": "Fichier trop volumineux."}, status_code=413)
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled(_request: Request, exc: Exception) -> JSONResponse:
    """Erreur inattendue : message générique, aucune trace dans la réponse."""
    logger.error("Erreur non gérée (%s)", type(exc).__name__)
    return JSONResponse({"detail": "Erreur interne."}, status_code=500)


@app.get("/health")
def health() -> dict[str, object]:
    """Sonde de vie ; indique aussi si le binaire Tesseract est trouvé."""
    return {"status": "ok", "tesseract": shutil.which(TESSERACT_CMD) is not None}


@app.post("/ocr", response_model=OCRResponse)
def ocr(
    file: Annotated[UploadFile, File()],
    lang: Annotated[str, Form()] = DEFAULT_LANG,
) -> OCRResponse:
    """Reconnaît le texte d'une image de page."""
    if lang not in ALLOWED_LANGS:
        raise _fail(400, "Langue non autorisée.")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _fail(413, "Fichier trop volumineux (20 Mo maximum).")
    if not data:
        raise _fail(400, "Fichier vide.")
    validate_image(data)
    tsv = run_tesseract(data, lang)
    text, confidence = parse_tsv(tsv)
    return OCRResponse(text=text, confidence=confidence)
