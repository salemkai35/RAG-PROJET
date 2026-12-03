#!/usr/bin/env bash
# Déploiement « git clone + build local » sur un serveur Rocky Linux 10.1 AYANT accès au réseau
# (test / préproduction, ou registre et miroirs internes). Pour un serveur hors ligne : offline_install.sh.
# Usage : scripts/deploy.sh [--update] [--with-ocr] [--self-signed-cert] [--yes]
#   (défaut)            installation idempotente (relançable)
#   --update            mise à jour : sauvegarde, git pull --ff-only, reconstruction, migrations, contrôles
#   --with-ocr          active aussi le service OCR Tesseract (profil compose « ocr »)
#   --self-signed-cert  génère un certificat AUTO-SIGNÉ (test uniquement) si tls/ est vide
#   --yes               accepte un arbre git modifié lors de --update
# Première installation : exporter PUBLIC_URL (https://...) et CRAG_BOOTSTRAP_ADMIN_EMAILS avant l'appel.
# À lancer depuis la racine du dépôt cloné. Code de sortie 3 : certificat TLS à fournir ; 4 : check-config en échec.
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

UPDATE=0
WITH_OCR=0
SELF_SIGNED=0
YES=0
while (($#)); do
    case "$1" in
        --update) UPDATE=1; shift ;;
        --with-ocr) WITH_OCR=1; shift ;;
        --self-signed-cert) SELF_SIGNED=1; shift ;;
        --yes) YES=1; shift ;;
        -h|--help) sed -n '2,11p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) die "option inconnue : $1" ;;
    esac
done

[[ -f compose.yaml && -e .git ]] || die "lancer depuis la racine du dépôt cloné (compose.yaml et .git requis) : $CRAG_ROOT"
init_log deploy
require_cmd docker git python3 awk grep sed tr
docker compose version >/dev/null 2>&1 || die "plugin docker compose introuvable"

# Compose : surcouche de production + construction locale (exportée pour backup.sh et restore.sh).
COMPOSE_FILES="-f compose.yaml -f compose.prod.yaml -f compose.build.yaml"
if ((WITH_OCR)); then
    COMPOSE_FILES="$COMPOSE_FILES --profile ocr" # option globale placée avant la sous-commande : à vérifier
fi
export COMPOSE_FILES

# set_env_kv FICHIER CLE VALEUR : remplace (ou ajoute) CLE=VALEUR, y compris une ligne commentée « # CLE= ».
# (même définition que offline_install.sh ; la valeur passe par l'environnement, jamais par argv)
set_env_kv() {
    KV_VALUE="$3" awk -v k="$2" '
        !done && $0 ~ ("^#? ?" k "=") { print k "=" ENVIRON["KV_VALUE"]; done = 1; next }
        { print }
        END { if (!done) print k "=" ENVIRON["KV_VALUE"] }
    ' "$1" >"$1.tmp.$$"
    mv -- "$1.tmp.$$" "$1"
}

# env_set_if_absent CLE VALEUR : n'écrit que si CLE est vide dans .env (jamais d'écrasement).
env_set_if_absent() {
    if [[ -z "$(env_get "$1")" ]]; then
        set_env_kv .env "$1" "$2"
        log ".env : $1 fixé"
    fi
}

# compose_tag PREFIXE : tag d'image tierce lu dans compose.yaml (ligne « image: PREFIXE... »).
compose_tag() {
    local t
    t="$(grep -E "^[[:space:]]+image:[[:space:]]+$1" compose.yaml | head -n 1 | awk '{print $2}')"
    [[ -n "$t" ]] || die "image $1 introuvable dans compose.yaml"
    printf '%s' "$t"
}

# git_tag : version de l'arbre courant, valide comme tag d'image.
git_tag() {
    git describe --always --dirty | tr -c 'A-Za-z0-9_.\n-' '-'
}

# check_env : variables critiques et valeurs d'exemple (mêmes contrôles qu'offline_install.sh).
check_env() {
    local v
    for v in PUBLIC_URL APP_IMAGE OCR_IMAGE POSTGRES_IMAGE OPENWEBUI_IMAGE NGINX_IMAGE CRAG_BOOTSTRAP_ADMIN_EMAILS; do
        [[ -n "$(env_get "$v")" ]] || die "variable critique absente de .env : $v"
    done
    case "$(env_get PUBLIC_URL)" in
        https://*) ;;
        *) die "PUBLIC_URL doit commencer par https://" ;;
    esac
    [[ "$(env_get CRAG_BOOTSTRAP_ADMIN_EMAILS)" != "admin@example.org" ]] \
        || die "CRAG_BOOTSTRAP_ADMIN_EMAILS porte encore la valeur d'exemple"
    case "$(env_get PUBLIC_URL)" in *localhost*) warn "PUBLIC_URL pointe sur localhost : adapter si besoin" ;; esac
    local prov
    for prov in LLM EMBEDDING; do
        case "$(env_get "CRAG_${prov}_PROVIDER")" in
            ""|none) ;;
            *) [[ "$prov" != "EMBEDDING" || -n "$(env_get CRAG_EMBEDDING_DIM)" ]] \
                || die "CRAG_EMBEDDING_DIM est exigé quand un fournisseur d'embeddings est configuré" ;;
        esac
    done
    if grep -qE '^CRAG_[A-Z_]+=.*example' .env; then
        warn ".env contient encore des valeurs d'exemple (CRAG_*=...example...) : à adapter au serveur IA réel"
    fi
}

# build_and_pull : construit les images applicatives (pull des images de base) puis tire les images tierces.
build_and_pull() {
    run compose config -q || die "configuration compose invalide"
    log "docker compose build --pull (images de base récupérées depuis le réseau)"
    run compose build --pull || die "construction en échec" # --pull : à vérifier (doc docker compose build)
    log "docker compose pull (images tierces)"
    run compose pull --ignore-buildable || die "récupération des images en échec" # --ignore-buildable : à vérifier
}

# start_and_check : démarre (migrate s'exécute avant api/worker), attend /ready, lance check-config.
# Renvoie 0, ou 4 si check-config échoue (services laissés en place).
start_and_check() {
    log "docker compose up -d (migrations via le service migrate)"
    run compose up -d || die "démarrage en échec : consulter « docker compose logs migrate api »"
    wait_healthy postgres 300 || die "postgres non sain"
    wait_healthy api 300 || die "api non saine"
    wait_ready 180 || die "/ready ne répond pas 200 : consulter « docker compose logs api »"
    run compose ps || true
    log "contrôle de configuration : check-config"
    if run compose exec -T api python -m contract_rag.cli check-config; then
        log "check-config : OK"
        return 0
    fi
    warn "check-config : ÉCHEC (services laissés en place) ; corriger .env puis « docker compose up -d api worker »"
    return 4
}

final_notes() {
    cat >&2 <<MSG

  Étapes suivantes :
   1. Administrateur : CRAG_BOOTSTRAP_ADMIN_EMAILS dans .env désigne le(s) administrateur(s) initial(aux)
      (valeur actuelle : $(env_get CRAG_BOOTSTRAP_ADMIN_EMAILS)). Après modification : docker compose up -d api worker.
   2. Open WebUI : se connecter à $(env_get PUBLIC_URL), créer le compte administrateur Open WebUI, puis coller
      les Functions et Tools fournis dans openwebui/functions et openwebui/tools, et renseigner les Valves
      (voir openwebui/README.md).
   3. Sauvegardes : planifier scripts/backup.sh et tester régulièrement avec scripts/restore_test.sh.
   4. Pare-feu hôte : n'autoriser, depuis le réseau ai_egress, que le serveur IA.

MSG
}

# ============================================================================ mise à jour
if ((UPDATE)); then
    [[ -f .env ]] || die ".env absent : lancer d'abord une installation (sans --update)"
    if [[ -n "$(git status --porcelain)" ]]; then
        ((YES)) || die "modifications locales dans l'arbre git : les valider/écarter, ou relancer avec --yes"
        warn "arbre git modifié : poursuite demandée par --yes"
    fi
    OLD_TAG="$(env_get APP_IMAGE)"
    OLD_OCR="$(env_get OCR_IMAGE)"
    [[ -n "$OLD_TAG" ]] || die "APP_IMAGE absent de .env"
    log "image actuelle (retour arrière) : $OLD_TAG"

    log "sauvegarde préalable (scripts/backup.sh) ; abandon si elle échoue"
    BACKUP_DEST_DIR="${BACKUP_DEST:-$CRAG_ROOT/backups}"
    "$CRAG_SCRIPTS_DIR/backup.sh" --dest "$BACKUP_DEST_DIR" || die "sauvegarde en échec : mise à jour abandonnée, rien n'a été modifié"
    LAST_BACKUP="$(find "$BACKUP_DEST_DIR" -maxdepth 1 -type d -name 'crag-backup-[0-9]*-[0-9]*' 2>/dev/null | sort | tail -n 1)"
    [[ -n "$LAST_BACKUP" ]] || die "sauvegarde introuvable dans $BACKUP_DEST_DIR"
    log "sauvegarde : $LAST_BACKUP"
    OLD_REV="$(manifest_get "$LAST_BACKUP/manifest.json" alembic_revision || true)"

    log "git pull --ff-only"
    run git pull --ff-only || die "git pull --ff-only en échec (historique divergent ?)"
    NEW_TAG="contract-rag:$(git_tag)"
    NEW_OCR="contract-rag-ocr:$(git_tag)"
    set_env_kv .env APP_IMAGE "$NEW_TAG"
    set_env_kv .env OCR_IMAGE "$NEW_OCR"
    log "nouvelle image : $NEW_TAG"
    check_env

    build_and_pull
    rc=0
    start_and_check || rc=$?

    NEW_REV="$(psql_in_container "$DB_NAME" -At -c "SELECT coalesce(string_agg(version_num, ' '), '') FROM alembic_version" 2>/dev/null || true)"
    cat >&2 <<MSG

  Mise à jour terminée : $OLD_TAG -> $NEW_TAG
  Retour arrière (si nécessaire) :
    1. Remettre dans .env : APP_IMAGE=$OLD_TAG et OCR_IMAGE=${OLD_OCR:-<ancien tag>}
MSG
    if [[ -n "$NEW_REV" && "$NEW_REV" != "$OLD_REV" ]]; then
        cat >&2 <<MSG
    2. Une migration a été appliquée (révision $OLD_REV -> $NEW_REV) : restaurer d'abord la sauvegarde
         scripts/restore.sh $LAST_BACKUP --yes     (DESTRUCTIF : remplace la base et les volumes)
       puis : docker compose $COMPOSE_FILES up -d
MSG
    else
        cat >&2 <<MSG
    2. Aucune migration appliquée : docker compose $COMPOSE_FILES up -d api worker
       (la sauvegarde $LAST_BACKUP reste disponible)
MSG
    fi
    echo >&2
    log "mise à jour terminée (code $rc)"
    exit "$rc"
fi

# ============================================================================ installation
# --- 1. Preflight (secrets / TLS / .env absents non bloquants à ce stade)
log "preflight"
"$CRAG_SCRIPTS_DIR/preflight.sh" --install || die "preflight en échec : corriger puis relancer"

# --- 2. .env
if [[ ! -f .env ]]; then
    log "création de .env depuis .env.example"
    require_var PUBLIC_URL CRAG_BOOTSTRAP_ADMIN_EMAILS
    cp .env.example .env
    chmod 600 .env
    set_env_kv .env PUBLIC_URL "$PUBLIC_URL"
    set_env_kv .env CRAG_BOOTSTRAP_ADMIN_EMAILS "$CRAG_BOOTSTRAP_ADMIN_EMAILS"
else
    log ".env existant conservé"
    chmod 600 .env
    [[ -z "${PUBLIC_URL:-}" ]] || env_set_if_absent PUBLIC_URL "$PUBLIC_URL"
    [[ -z "${CRAG_BOOTSTRAP_ADMIN_EMAILS:-}" ]] || env_set_if_absent CRAG_BOOTSTRAP_ADMIN_EMAILS "$CRAG_BOOTSTRAP_ADMIN_EMAILS"
fi
TAG="$(git_tag)"
# .env.example fournit APP_IMAGE=contract-rag:dev : remplacé par le tag git, sauf choix explicite autre que « :dev ».
if [[ "$(env_get APP_IMAGE)" == "contract-rag:dev" ]]; then
    set_env_kv .env APP_IMAGE "contract-rag:$TAG"
fi
env_set_if_absent APP_IMAGE "contract-rag:$TAG"
env_set_if_absent OCR_IMAGE "contract-rag-ocr:$TAG"
env_set_if_absent POSTGRES_IMAGE "$(compose_tag pgvector/pgvector)"
env_set_if_absent OPENWEBUI_IMAGE "$(compose_tag ghcr.io/open-webui/open-webui)"
env_set_if_absent NGINX_IMAGE "$(compose_tag nginxinc/nginx-unprivileged)"
check_env

# --- 3. Secrets (gen_secrets.py ne remplace jamais un secret existant, n'affiche aucune valeur)
log "génération des secrets manquants (aucune valeur affichée)"
python3 -I scripts/gen_secrets.py
for f in db_superuser_password db_owner_password db_app_password identity_token_secret download_url_secret openwebui_secret_key openwebui.env; do
    [[ -s "secrets/$f" ]] || die "secret absent ou vide : secrets/$f"
done
cat >&2 <<'MSG'

  RAPPEL secrets : les conteneurs tournent en uid 10001 (application) et 999 (PostgreSQL). Rendre les fichiers
  lisibles par ces uid sans les ouvrir à tous (voir secrets/README.md), par exemple :
    setfacl -m u:10001:r secrets/identity_token_secret secrets/download_url_secret
    setfacl -m u:10001:r,u:999:r secrets/db_owner_password secrets/db_app_password
    setfacl -m u:999:r secrets/db_superuser_password
  Avec SELinux enforcing, vérifier l'étiquetage des fichiers montés (à vérifier, voir secrets/README.md).

MSG

# --- 4. Certificat TLS
if [[ ! -s tls/server.crt || ! -s tls/server.key ]]; then
    if ((SELF_SIGNED)); then
        warn "CERTIFICAT AUTO-SIGNÉ : réservé aux tests, ne jamais l'utiliser en production"
        require_cmd openssl
        "$CRAG_SCRIPTS_DIR/dev_cert.sh" || die "génération du certificat auto-signé en échec"
    else
        mkdir -p tls
        chmod 700 tls
        warn "certificat TLS absent : déposer tls/server.crt et tls/server.key (clé lisible par l'uid 101 de nginx, droits <= 0640)"
        warn "ou relancer avec --self-signed-cert (test uniquement) : scripts/deploy.sh"
        exit 3
    fi
else
    log "certificat TLS présent"
fi

# --- 5. Construction et récupération des images
build_and_pull

# --- 6. Démarrage et contrôles
rc=0
start_and_check || rc=$?

# --- 7. Consignes finales
final_notes
log "déploiement terminé (code $rc)"
exit "$rc"
