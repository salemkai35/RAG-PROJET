# syntax=docker/dockerfile:1
# Service OCR Tesseract (CPU), isolé des conteneurs applicatifs.

# EN PROD : figer par digest (python:3.12-slim-bookworm@sha256:...) et mettre à jour volontairement.
FROM python:3.12-slim-bookworm

# Paquets Debian bookworm (versions de la distribution) : figer par digest de l'image de base
# plutôt que par version de paquet ; Tesseract 5.3 dans bookworm. à vérifier
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-fra \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./

# Utilisateur non root (même UID que les autres services).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin ocr
USER 10001:10001

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OMP_THREAD_LIMIT=1

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"]

# Un seul worker : l'OCR est sérialisé par processus ; monter en charge par réplicas.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
