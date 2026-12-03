#!/usr/bin/env bash
# Installation sur le serveur HORS LIGNE à partir d'un paquet de scripts/offline_bundle.sh.
# Usage : BUNDLE_DIR/scripts/offline_install.sh BUNDLE_DIR --yes
# Le paquet sert de répertoire d'exploitation : ce script doit être lancé depuis BUNDLE_DIR/scripts.
# Première installation : exporter PUBLIC_URL et CRAG_BOOTSTRAP_ADMIN_EMAILS avant l'appel (écrits dans .env).
# Code de sortie 3 : étape incomplète (certificat TLS à fournir), relancer ensuite (idempotent).
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

BUNDLE_DIR=""
YES=0
while (($#)); do
    case "$1" in
        --yes) YES=1; shift ;;
        -h|--help) sed -n '2,7p' "${BASH_SOURCE[0]}"; exit 0 ;;
        -*) die "option inconnue : $1" ;;
        *) [[ -z "$BUNDLE_DIR" ]] || die "un seul dossier de paquet attendu"; BUNDLE_DIR="$1"; shift ;;
    esac
done
[[ -n "$BUNDLE_DIR" ]] || die "usage : offline_install.sh BUNDLE_DIR --yes"
require_yes "$YES" "charge des images Docker, écrit .env et secrets, démarre la pile"
[[ -d "$BUNDLE_DIR" ]] || die "dossier introuvable : $BUNDLE_DIR"
BUNDLE_DIR="$(cd "$BUNDLE_DIR" && pwd)"
[[ "$BUNDLE_DIR" == "$CRAG_ROOT" ]] || die "lancer le script depuis le paquet lui-même ($BUNDLE_DIR/scripts/offline_install.sh)"

init_log offline-install
require_cmd docker sha256sum python3 awk
[[ -f images.lock && -d images ]] || die "images.lock ou images/ absent du paquet"

# --- 1. Preflight (les secrets / TLS / .env absents ne sont pas bloquants à ce stade)
log "preflight"
"$CRAG_SCRIPTS_DIR/preflight.sh" --install || die "preflight en échec : corriger puis relancer"

# --- 2. Intégrité du paquet
verify_sha256sums "$BUNDLE_DIR"

# --- 3. Chargement des images
while IFS='|' read -r key tag digest id file; do
    [[ -z "$key" || "$key" == \#* ]] && continue
    [[ -f "$file" ]] || die "archive d'image absente : $file"
    log "docker load -i $file ($tag)"
    run docker load -i "$file" || die "docker load en échec : $file"
    got="$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null || true)"
    if [[ "$got" != "$id" ]]; then
        # Les identifiants peuvent différer selon le magasin d'images (classique / containerd) : à vérifier.
        warn "identifiant de $tag différent de images.lock (attendu $id, obtenu ${got:-absent}) ; intégrité déjà couverte par SHA256SUMS"
    fi
done <images.lock

lock_tag() { awk -F'|' -v k="$1" '$1 == k { print $2 }' images.lock; }

# set_env_kv FICHIER CLE VALEUR : remplace (ou ajoute) CLE=VALEUR, y compris une ligne commentée « # CLE= ».
set_env_kv() {
    KV_VALUE="$3" awk -v k="$2" '
        !done && $0 ~ ("^#? ?" k "=") { print k "=" ENVIRON["KV_VALUE"]; done = 1; next }
        { print }
        END { if (!done) print k "=" ENVIRON["KV_VALUE"] }
    ' "$1" >"$1.tmp.$$"
    mv -- "$1.tmp.$$" "$1"
}

# --- 4. .env
if [[ ! -f .env ]]; then
    log "création de .env depuis .env.example"
    require_var PUBLIC_URL CRAG_BOOTSTRAP_ADMIN_EMAILS
    cp .env.example .env
    chmod 600 .env
    set_env_kv .env PUBLIC_URL "$PUBLIC_URL"
    set_env_kv .env CRAG_BOOTSTRAP_ADMIN_EMAILS "$CRAG_BOOTSTRAP_ADMIN_EMAILS"
    set_env_kv .env APP_IMAGE "$(lock_tag APP_IMAGE)"
    set_env_kv .env OCR_IMAGE "$(lock_tag OCR_IMAGE)"
    set_env_kv .env POSTGRES_IMAGE "$(lock_tag POSTGRES_IMAGE)"
    set_env_kv .env OPENWEBUI_IMAGE "$(lock_tag OPENWEBUI_IMAGE)"
    set_env_kv .env NGINX_IMAGE "$(lock_tag NGINX_IMAGE)"
else
    log ".env existant conservé"
fi
# Variables critiques (obligatoires dans tous les cas).
for v in PUBLIC_URL APP_IMAGE POSTGRES_IMAGE OPENWEBUI_IMAGE NGINX_IMAGE CRAG_BOOTSTRAP_ADMIN_EMAILS CRAG_EMBEDDING_DIM; do
    [[ -n "$(env_get "$v")" ]] || die "variable critique absente de .env : $v"
done
[[ "$(env_get CRAG_BOOTSTRAP_ADMIN_EMAILS)" != "admin@example.org" ]] || die "CRAG_BOOTSTRAP_ADMIN_EMAILS porte encore la valeur d'exemple"
case "$(env_get PUBLIC_URL)" in *localhost*) warn "PUBLIC_URL pointe sur localhost : adapter pour la production" ;; esac
if grep -qE '^CRAG_[A-Z_]+=.*example' .env; then
    warn ".env contient encore des valeurs d'exemple (CRAG_*=...example...) : à adapter au serveur IA réel"
fi

# --- 5. Secrets
missing=0
for f in db_superuser_password db_owner_password db_app_password identity_token_secret download_url_secret openwebui_secret_key openwebui.env; do
    [[ -s "secrets/$f" ]] || missing=1
done
if ((missing)); then
    log "génération des secrets manquants (gen_secrets.py ; aucune valeur affichée)"
    python3 -I scripts/gen_secrets.py
else
    log "secrets déjà présents"
fi
cat >&2 <<'MSG'

  RAPPEL secrets : les conteneurs tournent en uid 10001 (application) et 999 (PostgreSQL). Rendre les fichiers
  lisibles par ces uid sans les ouvrir à tous (voir secrets/README.md), par exemple :
    setfacl -m u:10001:r secrets/identity_token_secret secrets/download_url_secret
    setfacl -m u:10001:r,u:999:r secrets/db_owner_password secrets/db_app_password
    setfacl -m u:999:r secrets/db_superuser_password
  Avec SELinux enforcing, vérifier l'étiquetage des fichiers montés (à vérifier, voir secrets/README.md).

MSG

# --- 6. Certificat TLS
if [[ ! -s tls/server.crt || ! -s tls/server.key ]]; then
    mkdir -p tls
    chmod 700 tls
    warn "certificat TLS absent : déposer tls/server.crt et tls/server.key (clé lisible par l'uid 101 de nginx, droits <= 0640)"
    warn "puis relancer : scripts/offline_install.sh $BUNDLE_DIR --yes"
    exit 3
fi

# --- 7. Démarrage
run compose config -q || die "configuration compose invalide"
log "docker compose up -d"
run compose up -d || die "démarrage en échec"
wait_healthy postgres 300 || die "postgres non sain"
wait_healthy api 300 || die "api non saine"
wait_ready 180 || die "/ready ne répond pas 200 : consulter « docker compose logs api »"
run compose ps || true

cat >&2 <<MSG

  Installation terminée. Étapes suivantes :
   1. Administrateur : CRAG_BOOTSTRAP_ADMIN_EMAILS dans .env désigne le(s) administrateur(s) initial(aux)
      (valeur actuelle : $(env_get CRAG_BOOTSTRAP_ADMIN_EMAILS)). Après modification : docker compose up -d api worker.
   2. Open WebUI : se connecter à $(env_get PUBLIC_URL), créer le compte administrateur Open WebUI, puis coller
      les Functions et Tools fournis dans openwebui/functions et openwebui/tools (voir openwebui/README.md).
   3. Sauvegardes : planifier scripts/backup.sh et tester régulièrement avec scripts/restore_test.sh.
   4. Pare-feu hôte : n'autoriser, depuis le réseau ai_egress, que le serveur IA.

MSG
log "installation terminée"
