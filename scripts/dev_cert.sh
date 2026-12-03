#!/usr/bin/env bash
# Génère un certificat TLS auto-signé de DÉVELOPPEMENT dans ./tls/ (SAN : localhost, 127.0.0.1).
# Refuse d'écraser un certificat existant. Ne jamais utiliser en production.
set -euo pipefail

cd "$(dirname "$0")/.."
TLS_DIR="tls"
CRT="${TLS_DIR}/server.crt"
KEY="${TLS_DIR}/server.key"

if [[ -e "$CRT" || -e "$KEY" ]]; then
    echo "Refus d'écraser ${CRT} / ${KEY} : supprimez-les d'abord si c'est voulu." >&2
    exit 1
fi

mkdir -p "$TLS_DIR"
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$KEY" -out "$CRT" \
    -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"

# Dev : la clé doit être lisible par l'utilisateur non-root de nginx dans le conteneur
# (bind mount), d'où 0644. En prod, utiliser des droits plus stricts (voir secrets/README.md).
chmod 0644 "$KEY"
chmod 0644 "$CRT"
echo "Certificat de dev créé : ${CRT}"
