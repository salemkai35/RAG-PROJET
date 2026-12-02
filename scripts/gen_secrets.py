"""Génère les secrets manquants dans ./secrets/ (stdlib uniquement).

- Ne remplace jamais un fichier existant.
- N'affiche jamais les valeurs, seulement les noms de fichiers.
- Droits 0600 lorsque le système les gère.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

SECRETS_DIR = Path(__file__).resolve().parent.parent / "secrets"

SECRET_FILES = (
    "db_superuser_password",
    "db_owner_password",
    "db_app_password",
    "identity_token_secret",
    "download_url_secret",
    "openwebui_secret_key",
)


def _write_new(path: Path, content: str) -> bool:
    """Crée le fichier en mode exclusif ; renvoie False s'il existe déjà."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    # Le système de fichiers peut ne pas gérer les droits POSIX (Windows).
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return True


def main() -> None:
    SECRETS_DIR.mkdir(mode=0o700, exist_ok=True)

    for name in SECRET_FILES:
        created = _write_new(SECRETS_DIR / name, secrets.token_urlsafe(48))
        print(f"{'créé    ' if created else 'existant'}  {name}")

    # Clé d'API IA : fichier VIDE par défaut (API internes sans clé) ; y coller la clé si besoin.
    created = _write_new(SECRETS_DIR / "ai_api_key", "")
    print(f"{'créé    ' if created else 'existant'}  ai_api_key (vide)")

    # openwebui.env reprend la valeur du fichier openwebui_secret_key (sans l'afficher).
    env_path = SECRETS_DIR / "openwebui.env"
    key = (SECRETS_DIR / "openwebui_secret_key").read_text(encoding="utf-8").strip()
    created = _write_new(env_path, f"WEBUI_SECRET_KEY={key}\n")
    print(f"{'créé    ' if created else 'existant'}  openwebui.env")


if __name__ == "__main__":
    main()
