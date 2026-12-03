#!/usr/bin/env bash
# Restauration complète depuis une sauvegarde de scripts/backup.sh. DESTRUCTIF : la base contract_rag et le
# contenu des volumes documents et openwebui_data sont REMPLACÉS.
# Usage : scripts/restore.sh BACKUP_DIR --yes
# Variables : COMPOSE_PROJECT_NAME, COMPOSE_FILES, BACKUP_HELPER_IMAGE (sinon APP_IMAGE), CRAG_LOG_DIR.
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

BACKUP_DIR=""
YES=0
while (($#)); do
    case "$1" in
        --yes) YES=1; shift ;;
        -h|--help) sed -n '2,6p' "${BASH_SOURCE[0]}"; exit 0 ;;
        -*) die "option inconnue : $1" ;;
        *) [[ -z "$BACKUP_DIR" ]] || die "un seul dossier de sauvegarde attendu"; BACKUP_DIR="$1"; shift ;;
    esac
done
[[ -n "$BACKUP_DIR" ]] || die "usage : restore.sh BACKUP_DIR --yes"
require_yes "$YES" "remplace la base $DB_NAME et les volumes documents/openwebui_data du projet $COMPOSE_PROJECT_NAME"
[[ -d "$BACKUP_DIR" ]] || die "dossier introuvable : $BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"

init_log restore
require_cmd docker sha256sum tar
docker compose version >/dev/null 2>&1 || die "plugin docker compose introuvable"

START=$SECONDS
log "restauration depuis $BACKUP_DIR (projet $COMPOSE_PROJECT_NAME)"
do_restore "$BACKUP_DIR" || die "restauration en échec ; voir $LOG_FILE"
log "restauration terminée en $((SECONDS - START)) s"
