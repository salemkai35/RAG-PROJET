"""Configuration de l'application.

Toutes les variables d'environnement portent le préfixe ``CRAG_``.
Les secrets peuvent être fournis directement (``CRAG_DB_PASSWORD``) ou, de
préférence, via un fichier (``CRAG_DB_PASSWORD_FILE=/run/secrets/db_app_password``),
convention compatible avec les secrets Docker.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Champs secrets pouvant être chargés depuis un fichier ``<champ>_file``.
_SECRET_FIELDS = (
    "db_password",
    "db_migration_password",
    "identity_token_secret",
    "download_url_secret",
    "llm_api_key",
    "embedding_api_key",
    "rerank_api_key",
    "ocr_api_key",
)
_MIN_SECRET_LENGTH = 32


class ConfigError(RuntimeError):
    """Configuration invalide ou incomplète."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CRAG_", extra="ignore", case_sensitive=False, env_ignore_empty=True
    )

    # --- Général -----------------------------------------------------------
    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    # --- Base de données ---------------------------------------------------
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "contract_rag"
    # Rôle applicatif (DML uniquement) utilisé par l'API et le worker.
    db_user: str = "rag_app"
    db_password: SecretStr | None = None
    db_password_file: Path | None = None
    # Rôle propriétaire du schéma, utilisé uniquement par les migrations.
    db_migration_user: str = "rag_owner"
    db_migration_password: SecretStr | None = None
    db_migration_password_file: Path | None = None
    # URL complète facultative (tests) ; prioritaire sur les champs ci-dessus.
    database_url: str | None = None
    db_pool_size: int = 10

    # --- Identité transmise par Open WebUI ---------------------------------
    identity_token_secret: SecretStr | None = None
    identity_token_secret_file: Path | None = None
    identity_token_issuer: str = "open-webui"  # noqa: S105 - pas un secret
    identity_token_audience: str = "contract-rag"  # noqa: S105 - pas un secret
    identity_token_max_ttl_seconds: int = 120
    identity_token_leeway_seconds: int = 10
    # E-mails promus administrateurs à leur première connexion (séparés par des virgules).
    bootstrap_admin_emails: str = ""

    # --- Téléchargements (URL signées, lot 6) ------------------------------
    download_url_secret: SecretStr | None = None
    download_url_secret_file: Path | None = None
    download_url_ttl_seconds: int = 600
    # URL publique (ex. https://rag.iap.dz) pour des liens absolus ; vide = liens relatifs.
    public_url: str = ""

    # --- Stockage ----------------------------------------------------------
    storage_root: Path = Path("/data/documents")
    max_upload_mb: int = 100

    # --- AI Provider Layer -------------------------------------------------
    # En production : False ; seuls les hôtes de ``ai_allowed_hosts`` sont autorisés.
    allow_external_providers: bool = False
    ai_allowed_hosts: str = ""  # liste séparée par des virgules, ex. "ia.interne,10.0.0.5"
    ai_timeout_seconds: float = 120.0
    ai_max_retries: int = 3

    llm_provider: Literal["openai_compat", "none"] = "none"
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_api_key_file: Path | None = None

    embedding_provider: Literal["openai_compat", "tei", "none"] = "none"
    embedding_base_url: str | None = None
    embedding_model: str | None = None
    embedding_dim: int | None = None
    embedding_api_key: SecretStr | None = None
    embedding_api_key_file: Path | None = None

    rerank_provider: Literal["tei", "none"] = "none"
    rerank_base_url: str | None = None
    rerank_model: str | None = None
    rerank_api_key: SecretStr | None = None
    rerank_api_key_file: Path | None = None

    ocr_provider: Literal["openai_compat_vlm", "tesseract_http", "none"] = "none"
    ocr_base_url: str | None = None
    ocr_model: str | None = None
    ocr_api_key: SecretStr | None = None
    ocr_api_key_file: Path | None = None

    # --- Recherche et questions-réponses (lot 3) ------------------------------
    embedding_batch_size: int = 32
    search_candidates: int = 50  # candidats par méthode (plein texte, vecteurs)
    rrf_k: int = 60
    rerank_candidates: int = 30
    # Score minimal du reranker en dessous duquel on répond « information absente » (à calibrer).
    rerank_min_score: float | None = None
    qa_context_chunks: int = 8
    # Confiance OCR (0..1) en dessous de laquelle une page est signalée pour vérification.
    ocr_min_confidence: float = 0.6
    llm_max_tokens: int = 900

    # ----------------------------------------------------------------------
    @model_validator(mode="after")
    def _load_secret_files(self) -> Settings:
        for name in _SECRET_FIELDS:
            file_path: Path | None = getattr(self, f"{name}_file")
            if getattr(self, name) is None and file_path is not None:
                try:
                    value = file_path.read_text(encoding="utf-8").strip()
                except OSError as exc:
                    raise ConfigError(f"Secret illisible pour {name}: {file_path}") from exc
                if value:  # fichier vide = secret non fourni
                    object.__setattr__(self, name, SecretStr(value))
        return self

    @model_validator(mode="after")
    def _check_production(self) -> Settings:
        for name in ("identity_token_secret", "download_url_secret"):
            secret: SecretStr | None = getattr(self, name)
            if secret is not None and len(secret.get_secret_value()) < _MIN_SECRET_LENGTH:
                raise ConfigError(f"{name} doit contenir au moins {_MIN_SECRET_LENGTH} caractères")
        if self.env == "prod":
            missing = [
                n
                for n in ("identity_token_secret", "download_url_secret")
                if getattr(self, n) is None
            ]
            if self.database_url is None and self.db_password is None:
                missing.append("db_password")
            if missing:
                raise ConfigError(f"Secrets obligatoires en production : {', '.join(missing)}")
            if self.allow_external_providers:
                raise ConfigError("allow_external_providers est interdit en production")
        return self

    # --- Accesseurs ---------------------------------------------------------
    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def bootstrap_admins(self) -> frozenset[str]:
        return frozenset(
            e.strip().lower() for e in self.bootstrap_admin_emails.split(",") if e.strip()
        )

    @property
    def allowed_ai_hosts(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.ai_allowed_hosts.split(",") if h.strip())

    def require_identity_secret(self) -> str:
        if self.identity_token_secret is None:
            raise ConfigError("CRAG_IDENTITY_TOKEN_SECRET(_FILE) n'est pas configuré")
        return self.identity_token_secret.get_secret_value()

    def require_download_secret(self) -> str:
        if self.download_url_secret is None:
            raise ConfigError("CRAG_DOWNLOAD_URL_SECRET(_FILE) n'est pas configuré")
        return self.download_url_secret.get_secret_value()

    def _url(self, user: str, password: SecretStr | None, driver: str) -> str:
        if self.database_url is not None:
            parts = urlsplit(self.database_url)
            return parts._replace(scheme=driver).geturl()
        auth = quote(user, safe="")
        if password is not None:
            auth += ":" + quote(password.get_secret_value(), safe="")
        return f"{driver}://{auth}@{self.db_host}:{self.db_port}/{quote(self.db_name, safe='')}"

    def sqlalchemy_url(self) -> str:
        """URL SQLAlchemy (asynchrone, psycopg 3) du rôle applicatif."""
        return self._url(self.db_user, self.db_password, "postgresql+psycopg")

    def migration_sqlalchemy_url(self) -> str:
        """URL SQLAlchemy du rôle propriétaire (migrations uniquement)."""
        return self._url(self.db_migration_user, self.db_migration_password, "postgresql+psycopg")

    def psycopg_conninfo(self, *, migration: bool = False) -> str:
        """Chaîne de connexion libpq (utilisée par Procrastinate)."""
        if migration:
            return self._url(self.db_migration_user, self.db_migration_password, "postgresql")
        return self._url(self.db_user, self.db_password, "postgresql")


@lru_cache
def get_settings() -> Settings:
    return Settings()
