"""Garde-fous de confidentialité : contrôle des hôtes des fournisseurs d'IA."""

from __future__ import annotations

from urllib.parse import urlsplit

from contract_rag.ai.base import ProviderNotAllowed
from contract_rag.core.config import Settings


def check_url_allowed(url: str, settings: Settings) -> None:
    """Vérifie le schéma et l'hôte de ``url`` (aucune résolution DNS)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname  # déjà en minuscules, sans port
    except ValueError as exc:
        raise ProviderNotAllowed("URL de fournisseur invalide") from exc
    if parts.scheme not in ("http", "https"):
        raise ProviderNotAllowed("Le schéma de l'URL du fournisseur doit être http ou https")
    if not host:
        raise ProviderNotAllowed("URL de fournisseur sans hôte")
    if settings.allow_external_providers:
        return
    if host.lower() not in settings.allowed_ai_hosts:
        raise ProviderNotAllowed(f"Hôte non autorisé pour les fournisseurs d'IA : {host}")
