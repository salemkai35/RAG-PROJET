#!/usr/bin/env bash
# Sauvegarde complète Contract RAG : base (pg_dump -Fc), volumes documents et openwebui_data, manifeste, SHA256SUMS.
# Usage : scripts/backup.sh [--dest DIR] [--keep-days N]
#   --dest DIR       dossier de destination (défaut : $BACKUP_DEST ou ./backups)
#   --keep-days N    purge les sauvegardes crag-backup-* plus anciennes que N jours (défaut : 14)
# Variables : COMPOSE_PROJECT_NAME, COMPOSE_FILES, BACKUP_HELPER_IMAGE (sinon APP_IMAGE), CRAG_LOG_DIR.
# Limite : la base et les fichiers sont copiés à des instants légèrement différents ; pour une cohérence
# stricte, arrêter api/worker pendant la sauvegarde.
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

DEST="${BACKUP_DEST:-$CRAG_ROOT/backups}"
KEEP_DAYS=14

while (($#)); do
    case "$1" in
        --dest) [[ $# -ge 2 ]] || die "--dest exige un argument"; DEST="$2"; shift 2 ;;
        --keep-days) [[ $# -ge 2 ]] || die "--keep-days exige un argument"; KEEP_DAYS="$2"; shift 2 ;;
        -h|--help) sed -n '2,9p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) die "option inconnue : $1" ;;
    esac
done
[[ "$KEEP_DAYS" =~ ^[0-9]+$ && "$KEEP_DAYS" -ge 1 ]] || die "--keep-days doit être un entier >= 1"

init_log backup
require_cmd docker sha256sum tar stat date hostname find
docker compose version >/dev/null 2>&1 || die "plugin docker compose introuvable"
HELPER_IMAGE="$(helper_image)"

STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"
FINAL="$DEST/crag-backup-$STAMP"
TMP="$DEST/.tmp-crag-backup-$STAMP"
[[ ! -e "$FINAL" ]] || die "la sauvegarde existe déjà : $FINAL"
mkdir -m 700 "$TMP"
register_cleanup_dir "$TMP"

START=$SECONDS
log "démarrage de la sauvegarde -> $FINAL (projet $COMPOSE_PROJECT_NAME)"

[[ -n "$(container_id postgres)" ]] || die "le conteneur postgres n'est pas démarré"
wait_healthy postgres 60 || die "postgres n'est pas sain"

# --- Base de données
log "pg_dump -Fc $DB_NAME"
pg_in_container pg_dump -Fc "$DB_NAME" >"$TMP/db.dump" 2>>"$LOG_FILE"
[[ -s "$TMP/db.dump" ]] || die "dump vide"

# --- Volumes
log "archive du volume documents"
archive_volume documents "$TMP/documents.tar.gz"
log "archive du volume openwebui_data"
archive_volume openwebui_data "$TMP/openwebui.tar.gz"

# --- Mesures pour le manifeste
sql_scalar() { psql_in_container "$DB_NAME" -At -q -c "$1" | tr -d '\r'; }
DOC_COUNT="$(sql_scalar 'SELECT count(*) FROM documents')"
CHUNK_COUNT="$(sql_scalar 'SELECT count(*) FROM chunks')"
ALEMBIC_REV="$(sql_scalar "SELECT coalesce(string_agg(version_num, ' '), '') FROM alembic_version")"
[[ "$DOC_COUNT" =~ ^[0-9]+$ && "$CHUNK_COUNT" =~ ^[0-9]+$ ]] || die "comptages invalides (documents=$DOC_COUNT, chunks=$CHUNK_COUNT)"
[[ -n "$ALEMBIC_REV" ]] || die "alembic_version vide"

size_of() { stat -c %s "$1"; }

images_json() {
    local svc cid first=1 cfg id
    printf '  "images": {\n'
    for svc in postgres migrate api worker openwebui nginx; do
        cid="$(compose ps -q -a "$svc" 2>/dev/null | head -n 1 || true)"
        [[ -n "$cid" ]] || continue
        cfg="$(docker inspect --format '{{.Config.Image}}' "$cid")"
        id="$(docker inspect --format '{{.Image}}' "$cid")"
        if ((first)); then first=0; else printf ',\n'; fi
        printf '    %s: {"image": %s, "id": %s}' "$(json_str "$svc")" "$(json_str "$cfg")" "$(json_str "$id")"
    done
    printf '\n  }\n'
}

{
    printf '{\n'
    printf '  "format": 1,\n'
    printf '  "created_at": %s,\n' "$(json_str "$(date '+%Y-%m-%dT%H:%M:%S%z')")"
    printf '  "host": %s,\n' "$(json_str "$(hostname)")"
    printf '  "project": %s,\n' "$(json_str "$COMPOSE_PROJECT_NAME")"
    printf '  "database": %s,\n' "$(json_str "$DB_NAME")"
    printf '  "alembic_revision": %s,\n' "$(json_str "$ALEMBIC_REV")"
    printf '  "documents_count": %s,\n' "$DOC_COUNT"
    printf '  "chunks_count": %s,\n' "$CHUNK_COUNT"
    printf '  "db_dump_bytes": %s,\n' "$(size_of "$TMP/db.dump")"
    printf '  "documents_archive_bytes": %s,\n' "$(size_of "$TMP/documents.tar.gz")"
    printf '  "openwebui_archive_bytes": %s,\n' "$(size_of "$TMP/openwebui.tar.gz")"
    printf '  "helper_image": %s,\n' "$(json_str "$HELPER_IMAGE")"
    images_json
    printf '}\n'
} >"$TMP/manifest.json"

(cd "$TMP" && sha256sum db.dump documents.tar.gz openwebui.tar.gz manifest.json >SHA256SUMS)

# --- Contrôle d'intégrité avant publication
log "contrôle : pg_restore --list"
pg_in_container pg_restore --list <"$TMP/db.dump" >/dev/null 2>>"$LOG_FILE" || die "dump illisible (pg_restore --list)" # lecture sur stdin : à vérifier
log "contrôle : tar -tzf"
tar -tzf "$TMP/documents.tar.gz" >/dev/null || die "documents.tar.gz illisible"
tar -tzf "$TMP/openwebui.tar.gz" >/dev/null || die "openwebui.tar.gz illisible"
verify_sha256sums "$TMP"

# --- Publication atomique (même système de fichiers : renommage)
mv -- "$TMP" "$FINAL"
log "sauvegarde publiée : $FINAL (documents=$DOC_COUNT, passages=$CHUNK_COUNT, alembic=$ALEMBIC_REV)"

# --- Purge
log "purge des sauvegardes de plus de $KEEP_DAYS jours dans $DEST"
find "$DEST" -maxdepth 1 -type d -name 'crag-backup-[0-9]*-[0-9]*' -mtime "+$KEEP_DAYS" \
    ! -path "$FINAL" -print -exec rm -rf -- {} + 2>>"$LOG_FILE" | while IFS= read -r p; do log "supprimé : $p"; done

log "terminé en $((SECONDS - START)) s"
