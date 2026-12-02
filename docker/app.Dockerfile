# syntax=docker/dockerfile:1
# Image applicative unique : api, worker et migrate (commande différente dans compose).

# Base : python:3.12-slim-bookworm (tag vérifié sur Docker Hub).
# EN PROD : figer par digest (python:3.12-slim-bookworm@sha256:...) et mettre à jour volontairement.
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
# uv : version issue de la dernière release GitHub astral-sh/uv ; existence du tag ghcr.io à vérifier.
# à vérifier (et figer par digest en prod)
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.12

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------- builder
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /uvx /usr/local/bin/

# Pas de téléchargement de Python (on utilise celui de l'image), copie plutôt que hardlink (cache mount).
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# 1) Dépendances seules (couche mise en cache tant que pyproject/uv.lock ne changent pas).
#    Le fichier README.md est requis par pyproject (readme = ...) au moment de la construction du paquet.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-dev --no-editable --no-install-project

# 2) Projet lui-même, installé (non éditable) dans le venv.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# Migrations Alembic (exécutées par le service migrate depuis /app).
COPY alembic.ini ./
COPY migrations ./migrations
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---------------------------------------------------------------- final
FROM ${PYTHON_IMAGE} AS final

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}"

# Utilisateur non-root uid/gid 10001 ; /data/documents lui appartient
# (un volume nommé neuf hérite de ces droits au premier montage).
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data/documents \
    && chown -R 10001:10001 /data

WORKDIR /app
# Aucun compilateur ici : seul le venv construit est copié.
COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv
COPY --from=builder --chown=10001:10001 /app/migrations /app/migrations
COPY --from=builder --chown=10001:10001 /app/alembic.ini /app/alembic.ini

USER 10001:10001
EXPOSE 8000

# Santé de l'API (GET /health, sans base de données).
# Désactivé pour worker et migrate dans compose (healthcheck: disable: true).
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"]

# Commande par défaut = API ; surchargée pour worker et migrate.
CMD ["uvicorn", "contract_rag.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
