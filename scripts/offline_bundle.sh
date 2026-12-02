#!/usr/bin/env bash
# Construit le paquet d'installation hors ligne (à lancer sur une machine CONNECTÉE, avec Docker).
# Usage : scripts/offline_bundle.sh OUT_DIR
# Variables : BUNDLE_VERSION (défaut : date + révision git si disponible), CRAG_LOG_DIR.
# Contenu : images/*.tar (docker save), images.lock (digests), compose, configs, scripts, openwebui/, docs,
# secrets/README.md, .env.example, SHA256SUMS, bundle-manifest.json. JAMAIS de secret.
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

(($# == 1)) || die "usage : offline_bundle.sh OUT_DIR"
OUT_DIR="$1"
[[ ! -e "$OUT_DIR" ]] || die "$OUT_DIR existe déjà : refus d'écraser un paquet"
mkdir -p "$(dirname "$OUT_DIR")"
OUT_DIR="$(cd "$(dirname "$OUT_DIR")" && pwd)/$(basename "$OUT_DIR")"

init_log offline-bundle
require_cmd docker sha256sum find date hostname awk
docker compose version >/dev/null 2>&1 || die "plugin docker compose introuvable"

VERSION="${BUNDLE_VERSION:-}"
if [[ -z "$VERSION" ]]; then
    VERSION="$(date +%Y%m%d)"
    if command -v git >/dev/null 2>&1 && git -C "$CRAG_ROOT" rev-parse --short HEAD >/dev/null 2>&1; then
        VERSION="$VERSION-$(git -C "$CRAG_ROOT" rev-parse --short HEAD)"
    fi
fi
[[ "$VERSION" =~ ^[A-Za-z0-9._-]+$ ]] || die "BUNDLE_VERSION invalide : $VERSION"

WORK="$OUT_DIR.partial.$$"
mkdir -m 700 -p "$WORK/images"
register_cleanup_dir "$WORK"

# compose_yaml_image SERVICE : image déclarée pour SERVICE dans compose.yaml (sans commentaire).
compose_yaml_image() {
    awk -v svc="$1" '
        $0 ~ "^  " svc ":[[:space:]]*$" { insvc = 1; next }
        insvc && /^  [A-Za-z0-9_-]+:/ { insvc = 0 }
        insvc && /^    image:/ { sub(/^    image:[[:space:]]*/, ""); sub(/[[:space:]]+#.*$/, ""); print; exit }
    ' compose.yaml
}

APP_TAG="contract-rag:$VERSION"
OCR_TAG="contract-rag-ocr:$VERSION"
PG_TAG="$(compose_yaml_image postgres)"
OWUI_TAG="$(compose_yaml_image openwebui)"
NGINX_TAG="$(compose_yaml_image nginx)"
require_var PG_TAG OWUI_TAG NGINX_TAG

# --- Construction des images
log "docker build $APP_TAG"
run docker build -f docker/app.Dockerfile -t "$APP_TAG" . || die "build de l'image applicative en échec"
log "docker build $OCR_TAG"
run docker build -t "$OCR_TAG" services/ocr_tesseract || die "build de l'image OCR en échec"

# --- Images tierces (aux tags de compose.yaml)
for t in "$PG_TAG" "$OWUI_TAG" "$NGINX_TAG"; do
    log "docker pull $t"
    run docker pull "$t" || die "pull impossible : $t"
done

# --- Verrou (digests) et sauvegarde des images
# Format : CLE|TAG|REPO_DIGEST ("-" si construit localement)|IMAGE_ID|FICHIER
LOCK="$WORK/images.lock"
{
    printf '# Contract RAG - images du paquet (%s). Format : CLE|TAG|REPO_DIGEST|IMAGE_ID|FICHIER\n' "$VERSION"
} >"$LOCK"

add_image() { # CLE TAG FICHIER
    local key="$1" tag="$2" file="$3" digest id
    digest="$(docker image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{end}}' "$tag")"
    id="$(docker image inspect --format '{{.Id}}' "$tag")"
    printf '%s|%s|%s|%s|%s\n' "$key" "$tag" "${digest:--}" "$id" "images/$file" >>"$LOCK"
    log "docker save $tag -> images/$file"
    docker save -o "$WORK/images/$file" "$tag" || die "docker save en échec : $tag"
}
add_image APP_IMAGE "$APP_TAG" app.tar
add_image OCR_IMAGE "$OCR_TAG" ocr.tar
add_image POSTGRES_IMAGE "$PG_TAG" postgres.tar
add_image OPENWEBUI_IMAGE "$OWUI_TAG" openwebui.tar
add_image NGINX_IMAGE "$NGINX_TAG" nginx.tar

# --- Fichiers du dépôt
log "copie des fichiers d'exploitation"
cp compose.yaml compose.prod.yaml .env.example "$WORK/"
[[ -f README.md ]] && cp README.md "$WORK/"
mkdir -p "$WORK/docker" "$WORK/secrets" "$WORK/scripts"
cp -r docker/nginx docker/postgres "$WORK/docker/"
cp -r configs openwebui "$WORK/"
[[ -d docs ]] && cp -r docs "$WORK/"
cp -r scripts/. "$WORK/scripts/"
cp secrets/README.md "$WORK/secrets/README.md"
find "$WORK" -name '__pycache__' -type d -prune -exec rm -rf -- {} + 2>/dev/null || true
rm -rf -- "$WORK/scripts/logs" "$WORK/scripts/backups"

# --- Garde-fous : aucun secret dans le paquet
LEAK="$(find "$WORK" \( -path '*/secrets/*' ! -name README.md -o -name '.env' -o -name '*.key' -o -name '*.pem' \) -type f -print)"
[[ -z "$LEAK" ]] || die "fichier sensible dans le paquet : $LEAK"
if grep -rIlE '(PASSWORD|SECRET|API_KEY|TOKEN|SECRET_KEY)=[^[:space:]]+' "$WORK" --exclude=images.lock --exclude-dir=images --exclude-dir=scripts >"$WORK/.leak.tmp" 2>/dev/null \
    && [[ -s "$WORK/.leak.tmp" ]]; then
    # Le dossier scripts/ est exclu du balayage (il contient des gabarits « NOM=%s »).
    die "valeur d'allure secrète détectée dans : $(tr '\n' ' ' <"$WORK/.leak.tmp")"
fi
rm -f "$WORK/.leak.tmp"

# --- Manifeste du paquet
{
    printf '{\n'
    printf '  "format": 1,\n'
    printf '  "version": %s,\n' "$(json_str "$VERSION")"
    printf '  "created_at": %s,\n' "$(json_str "$(date '+%Y-%m-%dT%H:%M:%S%z')")"
    printf '  "build_host": %s,\n' "$(json_str "$(hostname)")"
    printf '  "docker_server": %s,\n' "$(json_str "$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '?')")"
    printf '  "images": [\n'
    first=1
    while IFS='|' read -r key tag digest id file; do
        [[ -z "$key" || "$key" == \#* ]] && continue
        if ((first)); then first=0; else printf ',\n'; fi
        printf '    {"key": %s, "tag": %s, "repo_digest": %s, "id": %s, "file": %s}' \
            "$(json_str "$key")" "$(json_str "$tag")" "$(json_str "$digest")" "$(json_str "$id")" "$(json_str "$file")"
    done <"$LOCK"
    printf '\n  ]\n}\n'
} >"$WORK/bundle-manifest.json"

# --- Sommes de contrôle (tout sauf SHA256SUMS lui-même)
(cd "$WORK" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum >SHA256SUMS)
verify_sha256sums "$WORK"

mv -- "$WORK" "$OUT_DIR"
log "paquet prêt : $OUT_DIR (version $VERSION). Copier ce dossier sur le serveur hors ligne."
log "rappel : le paquet ne contient ni secrets, ni certificat TLS, ni .env."
