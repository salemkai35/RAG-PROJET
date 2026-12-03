#!/usr/bin/env bash
# Test de restauration sur un projet compose JETABLE (crag-restore-test) : volumes neufs, aucun port publié,
# secrets temporaires, nginx/openwebui désactivés. Mesure le RTO, compare les comptages au manifest.json,
# écrit BACKUP_DIR/restore-test-report.json, puis détruit le projet (down -v).
# Usage : scripts/restore_test.sh BACKUP_DIR
# Code de sortie != 0 si la restauration échoue ou si un comptage / la révision alembic diffère.
# Ne touche jamais au projet de production (le nom de projet est forcé).
set -Eeuo pipefail
umask 077

# Le nom de projet doit être fixé AVANT de charger common.sh.
export COMPOSE_PROJECT_NAME="crag-restore-test"

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

[[ "$COMPOSE_PROJECT_NAME" == "crag-restore-test" ]] || die "nom de projet inattendu : $COMPOSE_PROJECT_NAME"
(($# == 1)) || die "usage : restore_test.sh BACKUP_DIR"
[[ -d "$1" ]] || die "dossier introuvable : $1"
BACKUP_DIR="$(cd "$1" && pwd)"

init_log restore-test
require_cmd docker sha256sum tar head base64 tr date
docker compose version >/dev/null 2>&1 || die "plugin docker compose introuvable"

# Secrets jetables : dans le dépôt (même étiquetage SELinux que ./secrets), lisibles par tous car sans valeur.
SECRETS_TMP="$(mktemp -d "$CRAG_ROOT/.restore-test-secrets.XXXXXX")"
register_cleanup_dir "$SECRETS_TMP"
export CRAG_TEST_SECRETS_DIR="$SECRETS_TMP"
export COMPOSE_FILES="-f compose.yaml -f compose.prod.yaml -f scripts/compose.restore-test.yaml"
export PUBLIC_URL="${PUBLIC_URL:-https://restore-test.invalid}"
export RESTORE_STOP_SERVICES="api worker"
export RESTORE_START_SERVICES="api worker"

gen_secret() { head -c 36 /dev/urandom | base64 | tr -d '\n=+/'; }
for n in db_superuser_password db_owner_password db_app_password identity_token_secret download_url_secret openwebui_secret_key; do
    gen_secret >"$SECRETS_TMP/$n"
done
printf 'WEBUI_SECRET_KEY=%s\n' "$(cat "$SECRETS_TMP/openwebui_secret_key")" >"$SECRETS_TMP/openwebui.env"
# Les conteneurs (uid 999 / 10001) doivent pouvoir lire ces fichiers jetables.
chmod 755 "$SECRETS_TMP"
chmod 644 "$SECRETS_TMP"/*

teardown() {
    log "destruction du projet jetable $COMPOSE_PROJECT_NAME (down -v)"
    if [[ "$COMPOSE_PROJECT_NAME" == "crag-restore-test" ]]; then
        compose down -v --remove-orphans >>"$LOG_FILE" 2>&1 || true
        local v
        for v in $(docker volume ls -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" 2>/dev/null); do
            docker volume rm -f "$v" >>"$LOG_FILE" 2>&1 || true
        done
    fi
}
register_cleanup_cmd teardown

# Reste éventuel d'un test précédent (projet jetable par définition).
teardown

MANIFEST="$BACKUP_DIR/manifest.json"
[[ -f "$MANIFEST" ]] || die "manifest.json absent dans $BACKUP_DIR"
EXP_DOCS="$(manifest_get "$MANIFEST" documents_count)"
EXP_CHUNKS="$(manifest_get "$MANIFEST" chunks_count)"
EXP_REV="$(manifest_get "$MANIFEST" alembic_revision)"
require_var EXP_DOCS EXP_CHUNKS EXP_REV

STARTED="$(date '+%Y-%m-%dT%H:%M:%S%z')"
T0=$SECONDS

log "démarrage de postgres (volumes neufs)"
run compose up -d postgres || die "démarrage de postgres impossible"
wait_healthy postgres 300 || die "postgres jetable non sain"

RESTORE_RC=0
do_restore "$BACKUP_DIR" || RESTORE_RC=$?
RTO=$((SECONDS - T0))
log "RTO mesuré : ${RTO} s (code de restauration : $RESTORE_RC)"

# --- Comparaison avec le manifeste
sql_scalar() { psql_in_container "$DB_NAME" -At -q -c "$1" 2>>"$LOG_FILE" | tr -d '\r'; }
ACT_DOCS="" ACT_CHUNKS="" ACT_REV=""
if ((RESTORE_RC == 0)); then
    ACT_DOCS="$(sql_scalar 'SELECT count(*) FROM documents' || true)"
    ACT_CHUNKS="$(sql_scalar 'SELECT count(*) FROM chunks' || true)"
    ACT_REV="$(sql_scalar "SELECT coalesce(string_agg(version_num, ' '), '') FROM alembic_version" || true)"
fi

MISMATCH=()
((RESTORE_RC == 0)) || MISMATCH+=("restauration en échec (code $RESTORE_RC)")
if ((RESTORE_RC == 0)); then
    [[ "$ACT_DOCS" == "$EXP_DOCS" ]] || MISMATCH+=("documents : attendu $EXP_DOCS, obtenu ${ACT_DOCS:-?}")
    [[ "$ACT_CHUNKS" == "$EXP_CHUNKS" ]] || MISMATCH+=("passages : attendu $EXP_CHUNKS, obtenu ${ACT_CHUNKS:-?}")
    [[ "$ACT_REV" == "$EXP_REV" ]] || MISMATCH+=("révision alembic : attendue $EXP_REV, obtenue ${ACT_REV:-?}")
fi

RESULT="ok"
((${#MISMATCH[@]} == 0)) || RESULT="echec"

# --- Rapport
REPORT="$BACKUP_DIR/restore-test-report.json"
{
    printf '{\n'
    printf '  "backup": %s,\n' "$(json_str "$(basename "$BACKUP_DIR")")"
    printf '  "started_at": %s,\n' "$(json_str "$STARTED")"
    printf '  "finished_at": %s,\n' "$(json_str "$(date '+%Y-%m-%dT%H:%M:%S%z')")"
    printf '  "project": %s,\n' "$(json_str "$COMPOSE_PROJECT_NAME")"
    printf '  "rto_seconds": %s,\n' "$RTO"
    printf '  "restore_exit_code": %s,\n' "$RESTORE_RC"
    printf '  "expected": {"documents": %s, "chunks": %s, "alembic_revision": %s},\n' \
        "$(json_str "$EXP_DOCS")" "$(json_str "$EXP_CHUNKS")" "$(json_str "$EXP_REV")"
    printf '  "actual": {"documents": %s, "chunks": %s, "alembic_revision": %s},\n' \
        "$(json_str "$ACT_DOCS")" "$(json_str "$ACT_CHUNKS")" "$(json_str "$ACT_REV")"
    printf '  "mismatches": ['
    sep=""
    for m in "${MISMATCH[@]}"; do printf '%s%s' "$sep" "$(json_str "$m")"; sep=", "; done
    printf '],\n'
    printf '  "result": %s\n' "$(json_str "$RESULT")"
    printf '}\n'
} >"$REPORT"
log "rapport écrit : $REPORT"

if [[ "$RESULT" != "ok" ]]; then
    for m in "${MISMATCH[@]}"; do warn "écart : $m"; done
    die "test de restauration : ÉCHEC"
fi
log "test de restauration : OK (RTO ${RTO} s)"
