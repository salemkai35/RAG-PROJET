# shellcheck shell=bash
# Fonctions partagées des scripts d'exploitation Contract RAG. À sourcer, jamais à exécuter.
# Cible : Rocky Linux 10.1, Docker CE + plugin compose, SELinux enforcing, hors ligne.
# Règles : aucun mot de passe en argument de ligne de commande ni dans les journaux ; les secrets sont lus
# à l'intérieur des conteneurs, depuis /run/secrets/*.

set -Eeuo pipefail
umask 077

CRAG_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CRAG_SCRIPTS_DIR="$(cd "$CRAG_LIB_DIR/.." && pwd)"
CRAG_ROOT="$(cd "$CRAG_SCRIPTS_DIR/.." && pwd)"
cd "$CRAG_ROOT"

DB_NAME="contract_rag"

# --------------------------------------------------------------------------- journal

LOG_FILE="${LOG_FILE:-}"

_emit() {
    local lvl="$1"
    shift
    local line
    line="$(date '+%Y-%m-%dT%H:%M:%S%z') [$lvl] $*"
    printf '%s\n' "$line" >&2
    if [[ -n "$LOG_FILE" ]]; then
        printf '%s\n' "$line" >>"$LOG_FILE"
    fi
}

log()  { _emit INFO "$*"; }
warn() { _emit AVERT "$*"; }
die()  { _emit ERREUR "$*"; exit 1; }

# init_log NOM : ouvre un journal horodaté dans ${CRAG_LOG_DIR:-./logs} (droits 0700 / 0600).
init_log() {
    local dir="${CRAG_LOG_DIR:-$CRAG_ROOT/logs}"
    mkdir -p "$dir"
    chmod 700 "$dir" 2>/dev/null || true
    LOG_FILE="$dir/$1-$(date +%Y%m%d-%H%M%S).log"
    : >"$LOG_FILE"
    log "journal : $LOG_FILE"
}

# run CMD... : exécute en copiant sortie standard et erreur dans le journal. Ne pas utiliser si la
# sortie standard doit être capturée.
run() {
    local rc=0 line
    "$@" 2>&1 | while IFS= read -r line; do _emit CMD "$line"; done || rc="${PIPESTATUS[0]}"
    return "$rc"
}

# --------------------------------------------------------------------------- nettoyage

CRAG_CLEANUP_DIRS=()
CRAG_CLEANUP_CMDS=()

# register_cleanup_dir DIR : supprimé (rm -rf) à la sortie, succès ou échec.
register_cleanup_dir() { CRAG_CLEANUP_DIRS+=("$1"); }
# register_cleanup_cmd "commande" : évaluée à la sortie (ordre inverse d'enregistrement).
register_cleanup_cmd() { CRAG_CLEANUP_CMDS+=("$1"); }

_on_exit() {
    local rc=$? i
    trap - EXIT
    set +e
    for ((i = ${#CRAG_CLEANUP_CMDS[@]} - 1; i >= 0; i--)); do
        eval "${CRAG_CLEANUP_CMDS[$i]}" || true
    done
    for i in "${CRAG_CLEANUP_DIRS[@]}"; do
        [[ -n "$i" && -e "$i" ]] && rm -rf -- "$i"
    done
    if ((rc != 0)); then
        _emit ERREUR "échec (code $rc)${LOG_FILE:+ ; voir $LOG_FILE}"
    fi
    exit "$rc"
}
_on_err() { _emit ERREUR "commande en échec (code $1) ligne $2"; }
trap '_on_err $? $LINENO' ERR
trap '_on_exit' EXIT
trap 'die "interrompu (signal)"' INT TERM

# --------------------------------------------------------------------------- contrôles

require_cmd() {
    local c
    for c in "$@"; do
        command -v "$c" >/dev/null 2>&1 || die "commande requise introuvable : $c"
    done
}

# require_var NOM... : refuse de continuer si une variable obligatoire est vide ou absente.
require_var() {
    local v
    for v in "$@"; do
        [[ -n "${!v:-}" ]] || die "variable obligatoire manquante : $v"
    done
}

# require_yes "$YES" "description" : opération destructive, exige --yes explicite.
require_yes() {
    [[ "${1:-0}" == "1" ]] || die "opération destructive (${2:-}) : relancer avec --yes pour confirmer"
}

# env_get NOM : valeur de l'environnement, sinon de ./.env (lecture sans exécution du fichier).
env_get() {
    local n="$1" v
    if [[ -n "${!n:-}" ]]; then
        printf '%s' "${!n}"
        return 0
    fi
    [[ -f "$CRAG_ROOT/.env" ]] || return 0
    v="$(grep -E "^${n}=" "$CRAG_ROOT/.env" | tail -n 1 | cut -d= -f2- || true)"
    v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
    printf '%s' "$v"
}

# --------------------------------------------------------------------------- compose

COMPOSE_PROJECT_NAME="$(env_get COMPOSE_PROJECT_NAME)"
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-contract-rag}"
export COMPOSE_PROJECT_NAME
# Chaîne d'options, surchargeable : COMPOSE_FILES="-f compose.yaml -f compose.prod.yaml -f autre.yaml"
COMPOSE_FILES="${COMPOSE_FILES:--f compose.yaml -f compose.prod.yaml}"

compose() {
    local -a files
    read -r -a files <<<"$COMPOSE_FILES"
    docker compose "${files[@]}" "$@"
}

# container_id SERVICE : identifiant du conteneur (vide si absent).
container_id() { compose ps -q "$1" 2>/dev/null | head -n 1 || true; }

# wait_healthy SERVICE [SECONDES] : attend l'état « healthy » (ou « running » si pas de HEALTHCHECK).
wait_healthy() {
    local svc="$1" timeout="${2:-120}" cid st="" start=$SECONDS
    log "attente de $svc (max ${timeout}s)"
    while ((SECONDS - start < timeout)); do
        cid="$(container_id "$svc")"
        if [[ -n "$cid" ]]; then
            st="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || true)"
            if [[ "$st" == "healthy" || "$st" == "running" ]]; then
                log "$svc : $st"
                return 0
            fi
        fi
        sleep 3
    done
    warn "$svc : état final « ${st:-inconnu} » après ${timeout}s"
    return 1
}

# wait_ready [SECONDES] : sonde /ready de l'API, exécutée DANS le conteneur api (aucun port publié requis).
wait_ready() {
    local timeout="${1:-180}" start=$SECONDS
    log "attente de /ready (max ${timeout}s)"
    while ((SECONDS - start < timeout)); do
        if compose exec -T api python -c \
            "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3).status == 200 else 1)" \
            >/dev/null 2>&1; then
            log "/ready : OK"
            return 0
        fi
        sleep 3
    done
    warn "/ready : pas de réponse 200 après ${timeout}s"
    return 1
}

# --------------------------------------------------------------------------- PostgreSQL (dans le conteneur)

# pg_in_container OUTIL [ARGS...] : lance un outil client PostgreSQL (psql, pg_dump, pg_restore) dans le
# conteneur postgres, en superutilisateur « postgres ». Le mot de passe est lu dans /run/secrets DANS le
# conteneur ; il n'apparaît ni dans la ligne de commande hôte ni dans le journal.
pg_in_container() {
    local tool="$1"
    shift
    compose exec -T postgres sh -c \
        'PGPASSWORD="$(cat /run/secrets/db_superuser_password)"; export PGPASSWORD; exec "$0" -h 127.0.0.1 -U postgres "$@"' \
        "$tool" "$@"
}

# psql_in_container BASE [ARGS psql...] : SQL via -c ou sur l'entrée standard.
psql_in_container() {
    local db="$1"
    shift
    pg_in_container psql -X -d "$db" -v ON_ERROR_STOP=1 "$@"
}

# --------------------------------------------------------------------------- sommes de contrôle

# verify_sha256sums DIR : vérifie DIR/SHA256SUMS (chemins relatifs à DIR).
verify_sha256sums() {
    local dir="$1"
    [[ -f "$dir/SHA256SUMS" ]] || die "SHA256SUMS absent dans $dir"
    if (cd "$dir" && sha256sum --check --quiet --strict SHA256SUMS >/dev/null 2>>"${LOG_FILE:-/dev/stderr}"); then # --strict : à vérifier
        log "SHA256SUMS : OK ($dir)"
    else
        die "SHA256SUMS : écart d'intégrité dans $dir"
    fi
}

# --------------------------------------------------------------------------- JSON minimal (sans jq)

json_str() {
    local s="${1:-}"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//$'\n'/ }"
    s="${s//$'\t'/ }"
    printf '"%s"' "$s"
}

# manifest_get FICHIER CLE : valeur d'une clé à plat (une clé par ligne) écrite par backup.sh.
manifest_get() {
    sed -n "s/^ *\"$2\": *\"\{0,1\}\([^\",]*\)\"\{0,1\},\{0,1\} *\$/\1/p" "$1" | head -n 1
}

# --------------------------------------------------------------------------- volumes

# volume_name LOGIQUE : nom réel du volume compose (étiquettes compose, sinon <projet>_<nom>).
volume_name() {
    local logical="$1" found
    found="$(docker volume ls -q \
        --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" \
        --filter "label=com.docker.compose.volume=$logical" 2>/dev/null | head -n 1 || true)" # étiquettes : à vérifier
    printf '%s' "${found:-${COMPOSE_PROJECT_NAME}_${logical}}"
}

# ensure_volume LOGIQUE : crée le volume avec les étiquettes compose s'il n'existe pas ; affiche son nom.
ensure_volume() {
    local logical="$1" name
    name="$(volume_name "$logical")"
    if ! docker volume inspect "$name" >/dev/null 2>&1; then
        docker volume create \
            --label "com.docker.compose.project=$COMPOSE_PROJECT_NAME" \
            --label "com.docker.compose.volume=$logical" "$name" >/dev/null # à vérifier
        log "volume créé : $name"
    fi
    printf '%s' "$name"
}

# helper_image : image du conteneur jetable (tar, sh) ; BACKUP_HELPER_IMAGE sinon APP_IMAGE.
helper_image() {
    local img="${BACKUP_HELPER_IMAGE:-}"
    [[ -n "$img" ]] || img="$(env_get APP_IMAGE)"
    [[ -n "$img" ]] || die "définir BACKUP_HELPER_IMAGE ou APP_IMAGE (image fournissant sh et tar)"
    docker image inspect "$img" >/dev/null 2>&1 || die "image absente localement : $img (docker load ?)"
    printf '%s' "$img"
}

# Conteneur jetable, sans réseau. Capacités minimales (à vérifier sur Rocky 10 / SELinux enforcing).
_helper_ro() { # VOLUME IMAGE CMD...
    local vol="$1" img="$2"
    shift 2
    docker run --rm --network none --user 0:0 --cap-drop ALL --cap-add DAC_READ_SEARCH \
        --security-opt no-new-privileges:true --entrypoint tar \
        -v "$vol:/src:ro" "$img" "$@"
}
_helper_rw() { # VOLUME IMAGE ENTRYPOINT CMD...
    local vol="$1" img="$2" ep="$3"
    shift 3
    docker run --rm -i --network none --user 0:0 \
        --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
        --security-opt no-new-privileges:true --entrypoint "$ep" \
        -v "$vol:/dst" "$img" "$@"
}

# archive_volume LOGIQUE FICHIER.tar.gz : sauvegarde le volume monté en lecture seule.
archive_volume() {
    local vol img
    vol="$(volume_name "$1")"
    docker volume inspect "$vol" >/dev/null 2>&1 || die "volume introuvable : $vol"
    img="$(helper_image)"
    _helper_ro "$vol" "$img" -C /src -czf - . >"$2" 2>>"${LOG_FILE:-/dev/stderr}"
}

# restore_volume LOGIQUE FICHIER.tar.gz : vide le volume puis extrait l'archive.
restore_volume() {
    local logical="$1" archive="$2" vol img
    [[ -f "$archive" ]] || die "archive absente : $archive"
    tar -tzf "$archive" >/dev/null || die "archive illisible : $archive"
    vol="$(ensure_volume "$logical")"
    img="$(helper_image)"
    log "restauration du volume $vol"
    _helper_rw "$vol" "$img" sh -c 'find /dst -mindepth 1 -delete' </dev/null || return 1
    _helper_rw "$vol" "$img" tar -xzf - -C /dst --numeric-owner -p <"$archive" || return 1 # options tar : à vérifier
}

# --------------------------------------------------------------------------- restauration (partagée)

# Services arrêtés puis relancés ; surchargés par restore_test.sh.
RESTORE_STOP_SERVICES="${RESTORE_STOP_SERVICES:-api worker openwebui}"
RESTORE_START_SERVICES="${RESTORE_START_SERVICES:-api worker openwebui}"

# restore_database DUMP : recrée la base et restaure le dump (superutilisateur dans le conteneur).
restore_database() {
    local dump="$1"
    [[ -f "$dump" ]] || die "dump absent : $dump"
    log "recréation de la base $DB_NAME"
    psql_in_container postgres -c "DROP DATABASE IF EXISTS $DB_NAME WITH (FORCE)" || return 1 # WITH (FORCE) : PG13+, à vérifier
    psql_in_container postgres -c "CREATE DATABASE $DB_NAME OWNER rag_owner" || return 1
    psql_in_container "$DB_NAME" -q <<'EOSQL' || return 1
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;
ALTER SCHEMA public OWNER TO rag_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
EOSQL
    log "copie du dump dans le conteneur postgres puis pg_restore"
    compose exec -T postgres sh -c 'umask 077; cat > /tmp/crag-restore.dump' <"$dump" || return 1
    # Les entrées EXTENSION du TOC sont retirées : les extensions sont déjà créées par le superutilisateur
    # et rag_owner (rôle de --role) ne peut pas les créer. à vérifier (format des lignes de pg_restore --list)
    compose exec -T postgres sh -c '
        trap "rm -f /tmp/crag-restore.dump /tmp/crag-restore.list" EXIT
        PGPASSWORD="$(cat /run/secrets/db_superuser_password)"; export PGPASSWORD
        pg_restore --list /tmp/crag-restore.dump | grep -v -E " EXTENSION " > /tmp/crag-restore.list || true
        pg_restore -h 127.0.0.1 -U postgres -d '"$DB_NAME"' --no-owner --role=rag_owner --exit-on-error \
            --use-list=/tmp/crag-restore.list /tmp/crag-restore.dump
    ' </dev/null || return 1 # --no-owner / --role / --use-list : à vérifier (pg_restore 18)
    # Droits de niveau base (non inclus dans un dump sans -C), identiques à 01-init.sh.
    psql_in_container "$DB_NAME" -q <<'EOSQL' || return 1
REVOKE CONNECT ON DATABASE contract_rag FROM PUBLIC;
GRANT CONNECT ON DATABASE contract_rag TO rag_app;
GRANT USAGE ON SCHEMA public TO rag_app;
EOSQL
}

# do_restore BACKUP_DIR : enchaîne toute la restauration. Chaque étape renvoie un code d'erreur explicite
# (le script appelant peut donc l'utiliser dans un « if » sans perdre l'arrêt à la première erreur).
do_restore() {
    local bdir="$1"
    [[ -d "$bdir" ]] || { warn "dossier de sauvegarde introuvable : $bdir"; return 1; }
    local f
    for f in db.dump documents.tar.gz openwebui.tar.gz manifest.json SHA256SUMS; do
        [[ -f "$bdir/$f" ]] || { warn "fichier manquant : $bdir/$f"; return 1; }
    done
    (verify_sha256sums "$bdir") || return 1

    log "arrêt des services : $RESTORE_STOP_SERVICES"
    # shellcheck disable=SC2086
    run compose stop $RESTORE_STOP_SERVICES || return 1
    run compose up -d postgres || return 1
    wait_healthy postgres 300 || return 1

    restore_database "$bdir/db.dump" || return 1
    restore_volume documents "$bdir/documents.tar.gz" || return 1
    restore_volume openwebui_data "$bdir/openwebui.tar.gz" || return 1

    log "migrations"
    run compose run --rm --no-deps migrate || return 1
    log "démarrage des services : $RESTORE_START_SERVICES"
    # shellcheck disable=SC2086
    run compose up -d $RESTORE_START_SERVICES || return 1
    wait_healthy api 300 || return 1
    wait_ready 180 || return 1

    log "vérification du stockage (fichiers et empreintes SHA-256)"
    run compose run --rm --no-deps api python -m contract_rag.cli verify-storage || return 1
    return 0
}
