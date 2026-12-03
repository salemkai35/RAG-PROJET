#!/usr/bin/env bash
# Vérifications de l'hôte avant installation / exploitation (Rocky Linux 10.1, Docker CE, SELinux enforcing).
# Usage : scripts/preflight.sh [--install]
#   --install   avant la première installation : secrets, certificat TLS et .env absents = AVERTISSEMENT (et non ÉCHEC)
# Variables : MIN_FREE_GB (défaut 20), DOCKER_DATA_DIR (défaut : DockerRootDir de docker info).
# Sortie : 0 si aucun ÉCHEC ; 1 sinon. Résumé OK / AVERTISSEMENT / ÉCHEC en fin d'exécution.
set -Eeuo pipefail
umask 077

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

INSTALL_MODE=0
while (($#)); do
    case "$1" in
        --install) INSTALL_MODE=1; shift ;;
        -h|--help) sed -n '2,7p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) die "option inconnue : $1" ;;
    esac
done

MIN_FREE_GB="${MIN_FREE_GB:-20}"
[[ "$MIN_FREE_GB" =~ ^[0-9]+$ ]] || die "MIN_FREE_GB doit être un entier"

N_OK=0; N_WARN=0; N_FAIL=0
ok()   { N_OK=$((N_OK + 1));     log "[OK]            $*"; }
avert() { N_WARN=$((N_WARN + 1)); warn "[AVERTISSEMENT] $*"; }
echec() { N_FAIL=$((N_FAIL + 1)); _emit ECHEC "[ÉCHEC]         $*"; }
# manque FICHIER... : absent = ÉCHEC, ou AVERTISSEMENT en mode --install.
manque() { if ((INSTALL_MODE)); then avert "$*"; else echec "$*"; fi; }

# --- 1. CPU x86-64-v3
check_cpu() {
    local flags f missing=()
    if [[ ! -r /proc/cpuinfo ]]; then echec "/proc/cpuinfo illisible"; return; fi
    flags=" $(grep -m1 '^flags' /proc/cpuinfo | cut -d: -f2) "
    for f in avx2 bmi1 bmi2 fma movbe f16c; do
        [[ "$flags" == *" $f "* ]] || missing+=("$f")
    done
    # LZCNT est exposé sous le nom « abm » par le noyau Linux : à vérifier.
    [[ "$flags" == *" lzcnt "* || "$flags" == *" abm "* ]] || missing+=("lzcnt/abm")
    if ((${#missing[@]})); then
        echec "CPU sans x86-64-v3 : drapeaux manquants : ${missing[*]}"
    else
        ok "CPU x86-64-v3 (avx2 bmi1 bmi2 fma movbe f16c lzcnt)"
    fi
}

# --- 2. Système
check_os() {
    local id="" like="" ver=""
    if [[ -r /etc/os-release ]]; then
        id="$(. /etc/os-release; printf '%s' "${ID:-}")"
        like="$(. /etc/os-release; printf '%s' "${ID_LIKE:-}")"
        ver="$(. /etc/os-release; printf '%s' "${VERSION_ID:-}")"
    fi
    if [[ "$id" != "rocky" && "$id" != "rhel" && "$like" != *rhel* ]]; then
        echec "système non RHEL/Rocky (ID=${id:-?})"
    elif [[ "${ver%%.*}" != "10" ]]; then
        avert "version ${ver:-?} : la cible validée est Rocky/RHEL 10 (10.1)"
    else
        ok "système $id $ver"
    fi
}

# --- 3. SELinux
check_selinux() {
    local mode
    if ! command -v getenforce >/dev/null 2>&1; then
        avert "getenforce introuvable : état SELinux inconnu"
        return
    fi
    mode="$(getenforce)"
    if [[ "$mode" == "Enforcing" ]]; then ok "SELinux : Enforcing"; else avert "SELinux : $mode (Enforcing attendu)"; fi
    if command -v rpm >/dev/null 2>&1 && rpm -q container-selinux >/dev/null 2>&1; then
        ok "paquet container-selinux installé"
    elif [[ "$mode" == "Enforcing" ]]; then
        echec "paquet container-selinux absent (requis avec SELinux Enforcing)"
    else
        avert "paquet container-selinux absent"
    fi
}

# --- 4. Docker
check_docker() {
    if ! command -v docker >/dev/null 2>&1; then echec "docker introuvable"; return; fi
    ok "docker : $(docker --version 2>/dev/null || echo '?')"
    if docker compose version >/dev/null 2>&1; then
        ok "docker compose : $(docker compose version --short 2>/dev/null || docker compose version | head -n1)"
    else
        echec "plugin « docker compose » introuvable"
    fi
    if docker info >/dev/null 2>&1; then
        ok "démon Docker joignable"
    else
        echec "démon Docker injoignable (service arrêté ou droits insuffisants)"
    fi
}

# --- 5. Pare-feu
check_firewall() {
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet firewalld 2>/dev/null; then
        ok "firewalld actif"
        if command -v firewall-cmd >/dev/null 2>&1; then
            if firewall-cmd --get-zones 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
                ok "zone firewalld « docker » présente"
            else
                avert "zone firewalld « docker » absente (créée par Docker au démarrage si firewalld était actif) : à vérifier"
            fi
        fi
    else
        avert "firewalld inactif ou absent : vérifier le filtrage de ai_egress (nftables/iptables)"
    fi
    # Information : backend pare-feu de Docker (champ non garanti selon la version) : à vérifier.
    if docker info 2>/dev/null | grep -i 'firewall' >/dev/null; then
        log "docker info : $(docker info 2>/dev/null | grep -i 'firewall' | head -n 1 | sed 's/^ *//')"
    fi
}

# --- 6. Espace disque
check_disk() {
    local dir free_kb need_kb
    dir="${DOCKER_DATA_DIR:-$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)}"
    dir="${dir:-/var/lib/docker}"
    [[ -d "$dir" ]] || dir="/"
    free_kb="$(df -Pk "$dir" | awk 'NR==2 {print $4}')"
    need_kb=$((MIN_FREE_GB * 1024 * 1024))
    if ((free_kb >= need_kb)); then
        ok "espace libre sur $dir : $((free_kb / 1024 / 1024)) Go (seuil ${MIN_FREE_GB} Go)"
    else
        echec "espace libre sur $dir : $((free_kb / 1024 / 1024)) Go < seuil ${MIN_FREE_GB} Go"
    fi
}

# --- 7. Ports 80 / 443
check_ports() {
    local p out
    if ! command -v ss >/dev/null 2>&1; then avert "ss introuvable : ports non vérifiés"; return; fi
    for p in 80 443; do
        out="$(ss -Hltn "( sport = :$p )" 2>/dev/null || true)"
        if [[ -z "$out" ]]; then
            ok "port $p libre"
        elif ss -Hltnp "( sport = :$p )" 2>/dev/null | grep -q docker-proxy; then
            avert "port $p déjà publié par Docker (déploiement existant ?)"
        else
            echec "port $p déjà utilisé par un autre processus"
        fi
    done
}

# --- 8. Secrets et TLS
mode_ok() { # FICHIER : droits <= 0640
    local m
    m="$(stat -c %a "$1")"
    (((8#$m & ~8#640) == 0))
}

check_files() {
    local f
    for f in db_superuser_password db_owner_password db_app_password identity_token_secret \
        download_url_secret openwebui_secret_key openwebui.env; do
        if [[ ! -s "secrets/$f" ]]; then
            manque "secret absent ou vide : secrets/$f"
        elif mode_ok "secrets/$f"; then
            ok "secrets/$f (droits $(stat -c %a "secrets/$f"))"
        else
            echec "secrets/$f : droits $(stat -c %a "secrets/$f") > 0640"
        fi
    done
    for f in server.crt server.key; do
        if [[ ! -s "tls/$f" ]]; then
            manque "tls/$f absent (fournir le certificat TLS)"
        elif mode_ok "tls/$f"; then
            ok "tls/$f (droits $(stat -c %a "tls/$f"))"
        else
            echec "tls/$f : droits $(stat -c %a "tls/$f") > 0640"
        fi
    done
    if [[ -s tls/server.crt ]] && command -v openssl >/dev/null 2>&1; then
        if openssl x509 -in tls/server.crt -noout -checkend 2592000 >/dev/null 2>&1; then
            ok "certificat TLS valide pour 30 jours au moins"
        else
            avert "certificat TLS expiré ou expirant sous 30 jours"
        fi
    fi
    if [[ -f .env ]]; then ok ".env présent"; else manque ".env absent (copier .env.example)"; fi
}

check_cpu
check_os
check_selinux
check_docker
check_firewall
check_disk
check_ports
check_files

log "RÉSUMÉ : OK=$N_OK AVERTISSEMENT=$N_WARN ÉCHEC=$N_FAIL"
if ((N_FAIL > 0)); then
    die "preflight : $N_FAIL point(s) bloquant(s)"
fi
log "preflight terminé sans échec"
