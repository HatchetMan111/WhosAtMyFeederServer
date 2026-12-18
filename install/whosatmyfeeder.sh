#!/usr/bin/env bash
# =============================================================================
#  🐦 WhosAtMyFeeder – One-Click-Installer (Proxmox VE)
#  https://github.com/HatchetMan111/WhosAtMyFeederServer
#
#  Erstellt einen unprivilegierten LXC-Container und installiert darin
#  WhosAtMyFeeder (https://github.com/mmcc-xx/WhosAtMyFeeder): den Frigate-
#  Sidecar, der Vögel an der Vogeltränke/Futterstelle per TFLite-Modell
#  bestimmt (Bird-Snapshots aus Frigate via MQTT), die Treffer in SQLite
#  speichert und eine Web-UI (Dashboard, Tages-/Stunden-Auswertung) zeigt.
#
#  Architektur im Container: Docker CE + die App aus dem GEPINNTEN Upstream-
#  Commit (787c6656, 2023-07-23 – letzter Master-Stand). Das offizielle
#  Docker-Hub-Image mmcc73/whosatmyfeeder:latest ist veraltet (2023-06-14)
#  und nur amd64 – deshalb baut der Installer das winzige offizielle
#  Dockerfile (python:3.8 + tflite_support-Wheels, amd64 UND arm64) lokal.
#  Web-UI auf Port 7766; Config unter /opt/whosatmyfeeder/config/config.yml
#  (Persistenz), SQLite-DB unter /opt/whosatmyfeeder/data/speciesid.db.
#
#  Voraussetzung für den Betrieb: Frigate (mit bird-Objekt + Snapshots) und
#  ein MQTT-Broker, den Frigate nutzt. Frigate-URL, MQTT-Server, MQTT-Auth,
#  Kameras, Objekt und Threshold fragt der Installer ab (oder per Option).
#
#  Installation (auf dem Proxmox-Host als root):
#    bash -c "$(wget --no-cache --no-cookies --header="Cache-Control: no-cache" -qLO - https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/install/whosatmyfeeder.sh)"
#
#  Mit Optionen (direkt hinter dem schließenden Anführungszeichen):
#    ... " --id 210 --ip 192.168.1.50/24 --gateway 192.168.1.1 \
#          --frigate-url http://192.168.1.100:5000 --mqtt-server 192.168.1.100 \
#          --cameras birdcam --threshold 0.7
#
#  Update / Deinstall / Status / Debug:
#    ... " --update | ... " --uninstall | ... " --status | ... " --debug
# =============================================================================

# shellcheck disable=SC1111  # deutsche Anführungszeichen („…“) sind Absicht
set -Eeuo pipefail

# ── Defaults ────────────────────────────────────────────────────────────────
INSTALLER_VERSION="1.2.0"   # wird in --status/-Logs ausgegeben – hilft bei Fehlersuche
APP_NAME="WhosAtMyFeeder"
APP_SLUG="whosatmyfeeder"
UPSTREAM_OWNER="mmcc-xx"
UPSTREAM_REPO="WhosAtMyFeeder"
UPSTREAM_REPO_URL="https://github.com/mmcc-xx/WhosAtMyFeeder.git"
# Upstream hat KEINE Releases/Tags; letzter Master-Commit (2023-07-23).
# Das ältere Docker-Hub-Image (2023-06, amd64-only) wird bewusst NICHT genutzt.
UPSTREAM_REF="787c6656431cd14526dd2c239d93aeb220303f08"
APP_DIR="/opt/whosatmyfeeder"   # Projektverzeichnis im Container
CT_ID=""                    # leer = automatisch nächste freie ID ab ID_SCAN_START
ID_SCAN_START=200
CT_HOSTNAME="whosatmyfeeder"
CT_STORAGE=""               # leer = automatisch (Thin-Pool zuerst, wie Community-Scripts)
CT_ROOTFS=10                # GB – python:3.8-Basis + pip-Wheels (opencv/tflite) + Modell/DB
CT_CORES=2                  # TFLite-Klassifikation (CPU) + Flask
CT_MEMORY=2048              # MB – Python + OpenCV/TFLite + Flask, kein GPU/Coral nötig
CT_SWAP=1024                # MB Puffer für Build/Pip-Spitzen
CT_BRIDGE="vmbr0"
CT_IP="dhcp"
CT_GATEWAY=""               # nur bei statischer IP nötig, z. B. 192.168.1.1
CT_PASSWORD=""              # leer = automatisch generieren
CT_SSHKEY=""                # Pfad ODER URL zu einer Public-Key-Datei (optional)
SSH_KEY_FILE=""             # aufgelöste Key-Datei für pct create
UNPRIV=1                    # 0 nur mit --privileged (nicht empfohlen)
UI_PORT=7766                # Web-UI (Host-Port; Upstream-Default 7766)
WEBUI_PORT=7766             # Web-UI-Port INNERHALB des App-Containers
TZ_NAME=""                  # leer = Zeitzone des Proxmox-Hosts übernehmen
# Frigate/MQTT-Konfiguration (Upstream-Beispielwerte als Default – werden
# interaktiv abgefragt bzw. per Option gesetzt und landen in config.yml)
FRIGATE_URL="http://192.168.1.75:5000"
FRIGATE_URL_SET=false
MQTT_SERVER="192.168.1.75"
MQTT_SERVER_SET=false
MQTT_AUTH=false
MQTT_AUTH_SET=false
MQTT_USER="username"
MQTT_USER_SET=false
MQTT_PASSWORD="password"
MQTT_PASSWORD_SET=false
CAMERAS="birdcam"
CAMERAS_SET=false
OBJECT="bird"
OBJECT_SET=false
THRESHOLD="0.7"
THRESHOLD_SET=false
UNINSTALL=false
UPDATE=false
STATUS_CHECK=false
FORCE_RECREATE=false
ASSUME_YES=false
NON_INTERACTIVE=false
INTERACTIVE=false
TMP_DIR=""
LOG_FILE="/tmp/${APP_SLUG}-installer-$(date +%Y%m%d-%H%M%S).log"
# Der fertige Einzeiler für Hinweise/Fehlerausgaben – exakt kopierbar (Optionen
# hinter dem schließenden Anführungszeichen; der Installer erkennt sie via $0-Fallback)
# shellcheck disable=SC2016  # Absicht: Literal, das zum Ausgeben gedacht ist
ONE_LINER='bash -c "$(wget --no-cache --no-cookies --header="Cache-Control: no-cache" -qLO - https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/install/whosatmyfeeder.sh)"'
# Erweiterte UI-Erweiterungen für die bestehende Web-UI (/settings, /gallery,
# /stats, Archiv, Benachrichtigungen, deutsche Namen, HA-Discovery) – aus diesem Repo
UI_RAW_BASE="https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/ui"

# ── Farben & Logging ───────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; NC='\033[0m'; BOLD='\033[1m'

info()  { echo -e "${BLUE}ℹ${NC}  $1"; }
ok()    { echo -e "${GREEN}✔${NC}  $1"; }
warn()  { echo -e "${YELLOW}⚠${NC}  $1"; }
err()   { echo -e "${RED}✘${NC}  $1" >&2; }
die()   { err "$1"; exit 1; }
header(){ echo -e "\n${CYAN}${BOLD}━━━ $1 ━━━${NC}"; }

# ── Vollständiges Log mitschneiden (Debugging-Anforderung) ─────────────────
mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
exec > >(tee "$LOG_FILE") 2>&1

# ── Cleanup & Fehlerkette ──────────────────────────────────────────────────
cleanup() {
    if [[ -n "${TMP_DIR:-}" && -d "$TMP_DIR" ]]; then
        rm -rf "$TMP_DIR"
    fi
}
trap cleanup EXIT

on_error() {
    local ec=$1 line=$2 cmd=$3
    err "Installationsfehler – Exit-Code ${ec} in Zeile ${line}"
    err "Fehlgeschlagener Befehl: ${cmd}"
    if [[ -f "$LOG_FILE" ]]; then
        info "Letzte Logzeilen (${LOG_FILE}):"
        tail -n 20 "$LOG_FILE" | sed 's/^/    /' || true
    fi
    if [[ -n "${CT_ID:-}" ]] && pct status "$CT_ID" &>/dev/null; then
        info "Container-Logs (Setup + Docker):"
        pct exec "$CT_ID" -- sh -c '
            tail -n 40 /var/log/whosatmyfeeder-setup.log 2>/dev/null
            echo "--- docker compose ps -a ---"
            docker compose --project-directory /opt/whosatmyfeeder ps -a 2>/dev/null || true
            echo "--- docker compose logs (letzte 30 Zeilen) ---"
            docker compose --project-directory /opt/whosatmyfeeder logs --tail 30 2>/dev/null || true
            echo "--- journalctl -u whosatmyfeeder ---"
            journalctl -u whosatmyfeeder --no-pager 2>/dev/null | tail -n 15 || true
        ' 2>/dev/null | sed 's/^/    /' || true
        info "Container $CT_ID wurde NICHT gelöscht – Inspektion: pct enter $CT_ID"
        info "Aufräumen: pct stop $CT_ID && pct destroy $CT_ID --purge"
    fi
    info "Vollständiges Log: $LOG_FILE"
    info "Neu ausführen mit vollem bash -x-Trace (exakter Befehl):"
    echo "    ${ONE_LINER} --debug"
    exit "$ec"
}
trap 'on_error $? $LINENO "$BASH_COMMAND"' ERR

# ── Debug-Modus (voller bash -x-Trace) ─────────────────────────────────────
# (Vor parse_args, damit --debug selbst noch mitgetraced wird.)
if [[ "${1:-}" == "--debug" || "$0" == "--debug" ]]; then
    set -x
fi

# ── Hilfsfunktionen ────────────────────────────────────────────────────────
find_free_id() {
    local id="$ID_SCAN_START" used
    while true; do
        used=false
        if pct list 2>/dev/null | awk '{print $1}' | grep -qx "$id"; then
            used=true
        fi
        if command -v qm >/dev/null 2>&1 \
            && qm list 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx "$id"; then
            used=true
        fi
        if [[ "$used" == "false" ]]; then
            echo "$id"
            return 0
        fi
        id=$((id + 1))
    done
}

find_ct_id_by_hostname() {
    pct list 2>/dev/null | awk -v h="$CT_HOSTNAME" '$NF==h {print $1; exit}'
}

get_ct_ip() {
    local ct_id="$1"
    if [[ "$CT_IP" != "dhcp" ]]; then
        echo "${CT_IP%%/*}"
        return 0
    fi
    pct exec "$ct_id" -- hostname -I 2>/dev/null | awk '{print $1}' || true
    return 0
}

wait_for_ct_network() {
    local id="$1" tries=0 ip=""
    info "Warte auf Netzwerk im Container (DHCP) ..."
    while true; do
        ip=$(pct exec "$id" -- hostname -I 2>/dev/null | awk '{print $1}' || true)
        if [[ -n "$ip" ]]; then
            ok "Container-IP: $ip"
            return 0
        fi
        tries=$((tries + 1))
        if [[ $tries -ge 60 ]]; then
            err "Container hat nach 60 s keine IP bekommen."
            info "Prüfe: pct exec $id -- ip a   und DHCP am Bridge-Interface ($CT_BRIDGE)"
            return 1
        fi
        sleep 1
    done
}

verify_ct_dns() {
    # IP allein reicht nicht – Docker-Images + get.docker.com brauchen Namensauflösung.
    # DHCP-DNS war live flaky: 3 Erfolge in Folge verlangen; eine Störung →
    # Fallback + dauerhafter dhclient-Hook.
    local id="$1" ok_count=0 tries=0
    info "Prüfe DNS im Container (3x hintereinander) ..."
    while true; do
        if pct exec "$id" -- getent hosts get.docker.com >/dev/null 2>&1; then
            ok_count=$((ok_count + 1))
            if [[ $ok_count -ge 3 ]]; then
                ok "DNS im Container funktioniert (3x bestätigt)"
                return 0
            fi
        else
            ok_count=0
        fi
        tries=$((tries + 1))
        if [[ $tries -ge 10 ]]; then
            break
        fi
        sleep 2
    done
    local host_ns ns_list
    host_ns=$(grep -h '^nameserver' /etc/resolv.conf 2>/dev/null | awk '{print $2}' | grep -v '^127\.' | head -1 || true)
    ns_list="1.1.1.1 8.8.8.8 9.9.9.9"
    if [[ -n "$host_ns" ]]; then
        ns_list="$host_ns $ns_list"
    fi
    warn "DNS im Container defekt – schreibe Fallback-Nameserver ($ns_list) nach /etc/resolv.conf"
    pct exec "$id" -- sh -c "printf 'nameserver %s\n' $ns_list > /etc/resolv.conf"
    pct exec "$id" -- bash -c 'mkdir -p /etc/dhcp/dhclient-enter-hooks.d && printf "make_resolv_conf() { :; }\n" > /etc/dhcp/dhclient-enter-hooks.d/no-dns'
    if pct exec "$id" -- getent hosts get.docker.com >/dev/null 2>&1; then
        ok "DNS-Fallback aktiv und gegen DHCP-Überschreiben geschützt – Auflösung funktioniert"
        return 0
    fi
    die "DNS im Container weiterhin ohne Funktion (auch mit Fallback).\n  Prüfe: pct exec $id -- cat /etc/resolv.conf && pct exec $id -- ping -c2 1.1.1.1\n  Firewall/Router: ausgehende DNS-Anfragen (Port 53) am Bridge-Netz erlauben."
}

ensure_ct_running() {
    local ct_id="$1"
    local state
    state=$(pct status "$ct_id" 2>/dev/null || echo "unknown")
    state="${state#status: }"
    if [[ "$state" == *"running"* ]]; then
        return 0
    fi
    warn "Container $ct_id läuft nicht (Status: ${state}) – starte ihn ..."
    if ! pct start "$ct_id" 2>&1 | tail -2; then
        die "Container $ct_id konnte nicht gestartet werden.\n  Manuell prüfen: pct start $ct_id && pct status $ct_id"
    fi
    info "Warte auf Netzwerk des Containers ..."
    local i ip=""
    for i in $(seq 1 60); do
        ip=$(pct exec "$ct_id" -- hostname -I 2>/dev/null | tr -d ' \n' || true)
        if [[ -n "$ip" ]]; then
            ok "Container läuft (IP: ${ip%% *})"
            return 0
        fi
        sleep 1
    done
    die "Container $ct_id hat nach 60 s keine IP (Bridge/Netz prüfen: pct exec $ct_id -- ip a)"
}

host_arch() {
    # Host-Architektur auf die Template-Suffixe mappen (Live-Grube: auf einem
    # x86-Host darf NIE ein arm64-Template gewählt werden, auch wenn es die
    # neuere Versionsnummer trägt).
    case "$(uname -m 2>/dev/null || echo "unbekannt")" in
        x86_64)         echo "amd64" ;;
        aarch64|arm64)  echo "arm64" ;;
        *)              echo "" ;;
    esac
}

verify_ct_started() {
    # `pct create --start 1` kann Exit 0 liefern, obwohl der Start intern
    # scheitert ("Failed to spawn container" – u. a. bei Architektur-Mismatch).
    local id="$1" state out=""
    state=$(pct status "$id" 2>/dev/null | awk '{print $2}' || true)
    if [[ "$state" == "running" ]]; then
        ok "Container $id läuft (Status: running)"
        return 0
    fi
    warn "Container $id läuft NICHT (Status: ${state:-unbekannt}) – 'pct create --start 1' hat es nicht gestartet."
    info "Start-Versuch mit vollständiger Fehlerausgabe:"
    out=$(pct start "$id" 2>&1 || true)
    while IFS= read -r line; do
        echo "    $line"
    done <<< "$out"
    if pct status "$id" 2>/dev/null | grep -q 'status: running'; then
        warn "Container $id läuft nach manuellem pct start – fahre fort."
        return 0
    fi
    die "Container $id startet nicht (pct create --start lief trotzdem Exit 0).\n  pct start sagte: ${out:-<keine Ausgabe>}\n  Häufigste Ursache: Template-Architektur passt nicht zum Host ($(uname -m) → $(host_arch || echo unbekannt)) – dies ist ein Installer-Bug, bitte melden.\n  Aufräumen: pct destroy $id --purge\n  Neu aufsetzen: ${ONE_LINER} --force\n  Manuell prüfen: pct start $id && pct status $id && journalctl -u pveproxy -n 50"
}

select_storage() {
    if [[ -n "$CT_STORAGE" ]]; then
        if command -v pvesm >/dev/null 2>&1; then
            if ! pvesm status --content rootdir 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx "$CT_STORAGE"; then
                die "Storage '$CT_STORAGE' existiert nicht oder unterstützt kein rootdir.\n  Verfügbar: pvesm status --content rootdir"
            fi
        fi
        return 0
    fi
    local name type
    local -a thin=() other=()
    if command -v pvesm >/dev/null 2>&1; then
        while read -r name type; do
            case "$type" in
                lvmthin|zfspool|btrfs) thin+=("$name") ;;
                dir|lvm)               other+=("$name") ;;
            esac
        done < <(pvesm status --content rootdir 2>/dev/null | awk 'NR>1 {print $1, $2}')
    fi
    if ((${#thin[@]})); then
        CT_STORAGE="${thin[0]}"
        info "Storage automatisch gewählt: ${CT_STORAGE} (Thin-Pool)"
    elif ((${#other[@]})); then
        CT_STORAGE="${other[0]}"
        warn "Kein Thin-Pool verfügbar – nutze '${CT_STORAGE}'. Prüfe den freien Platz!"
    else
        CT_STORAGE="local-lvm"
        warn "Storage nicht ermittelbar (pvesm) – Fallback 'local-lvm'."
    fi
}

# ── YAML-Helfer (Config lesen/schreiben) ───────────────────────────────────
unquote_yaml() {
    local v=${1:-}
    if [[ "$v" == \'*\' && ${#v} -ge 2 ]]; then
        v=${v#\'}; v=${v%\'}; v=${v//\'\'/\'}
    elif [[ "$v" == \"*\" && ${#v} -ge 2 ]]; then
        v=${v#\"}; v=${v%\"}
    fi
    printf '%s' "$v"
}

existing_get() { # key aus $TMP_DIR/existing-config.yml
    local key=$1
    [[ -f "$TMP_DIR/existing-config.yml" ]] || return 0
    awk -v k="${key}:" '$1==k { sub(/^[^:]*:[ ]*/, ""); print; exit }' "$TMP_DIR/existing-config.yml"
}

existing_cameras() {
    [[ -f "$TMP_DIR/existing-config.yml" ]] || return 0
    awk '
        /^  camera:[[:space:]]*$/ { in_c=1; next }
        in_c && /^[[:space:]]*-[[:space:]]+/ {
            sub(/^[[:space:]]*-[[:space:]]+/, "")
            if (out != "") out = out ","
            out = out $0
            next
        }
        in_c { in_c=0 }
        END { print out }
    ' "$TMP_DIR/existing-config.yml"
}

load_existing_config() { # ct_id – liest config.yml aus dem CT
    local ct_id="$1"
    : > "$TMP_DIR/existing-config.yml"
    pct exec "$ct_id" -- cat "$APP_DIR/config/config.yml" > "$TMP_DIR/existing-config.yml" 2>/dev/null || true
    [[ -s "$TMP_DIR/existing-config.yml" ]]
}

# ── Argumente parsen ───────────────────────────────────────────────────────
parse_args() {
    # Grube (bash -c): `bash -c "$(wget -qLO - URL)" --id 5` belegt das ERSTE
    # Argument nach dem Script-String mit $0, nicht $1 – die Option würde
    # still geschluckt. Fallback: startet $0 mit "-", ist es eine Option.
    local args=("$@")
    if [[ "$0" == -* ]]; then
        args=("$0" "$@")
    fi
    local i=0 arg
    while [[ $i -lt ${#args[@]} ]]; do
        arg="${args[$i]}"
        case "$arg" in
            --id)             CT_ID="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --hostname)       CT_HOSTNAME="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --storage)        CT_STORAGE="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --rootfs)         CT_ROOTFS="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --cores)          CT_CORES="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --memory)         CT_MEMORY="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --swap)           CT_SWAP="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --bridge)         CT_BRIDGE="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --ip)             CT_IP="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --gateway)        CT_GATEWAY="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --password)       CT_PASSWORD="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --sshkey)         CT_SSHKEY="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --port)           UI_PORT="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --tz)             TZ_NAME="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --frigate-url)    FRIGATE_URL="${args[$((i+1))]:-}"; FRIGATE_URL_SET=true; i=$((i+2)) ;;
            --mqtt-server)    MQTT_SERVER="${args[$((i+1))]:-}"; MQTT_SERVER_SET=true; i=$((i+2)) ;;
            --mqtt-user)      MQTT_USER="${args[$((i+1))]:-}"; MQTT_USER_SET=true; i=$((i+2)) ;;
            --mqtt-password)  MQTT_PASSWORD="${args[$((i+1))]:-}"; MQTT_PASSWORD_SET=true; i=$((i+2)) ;;
            --mqtt-no-auth)   MQTT_AUTH=false; MQTT_AUTH_SET=true; i=$((i+1)) ;;
            --cameras)        CAMERAS="${args[$((i+1))]:-}"; CAMERAS_SET=true; i=$((i+2)) ;;
            --object)         OBJECT="${args[$((i+1))]:-}"; OBJECT_SET=true; i=$((i+2)) ;;
            --threshold)      THRESHOLD="${args[$((i+1))]:-}"; THRESHOLD_SET=true; i=$((i+2)) ;;
            --version)        UPSTREAM_REF="${args[$((i+1))]:-}"; i=$((i+2)) ;;
            --privileged)     UNPRIV=0; i=$((i+1)) ;;
            --force)          FORCE_RECREATE=true; i=$((i+1)) ;;
            --yes|-y)         ASSUME_YES=true; i=$((i+1)) ;;
            --non-interactive) NON_INTERACTIVE=true; ASSUME_YES=true; i=$((i+1)) ;;
            --update)         UPDATE=true; i=$((i+1)) ;;
            --uninstall)      UNINSTALL=true; i=$((i+1)) ;;
            --status)         STATUS_CHECK=true; i=$((i+1)) ;;
            --debug)          set -x; i=$((i+1)) ;;
            --help|-h)        print_help; exit 0 ;;
            *) die "Unbekannte Option: ${arg}  (--help zeigt alle Optionen)" ;;
        esac
    done

    # --mqtt-user/--mqtt-password implizieren Auth, sofern nicht explizit --mqtt-no-auth
    if { $MQTT_USER_SET || $MQTT_PASSWORD_SET; } && ! $MQTT_AUTH_SET; then
        MQTT_AUTH=true
    fi

    # Validierung der Zahlen/Ports/Ref (landen direkt in pct/compose/config)
    if ! [[ "$UI_PORT" =~ ^[0-9]+$ ]] || [[ "$UI_PORT" -lt 1 || "$UI_PORT" -gt 65535 ]]; then
        die "Ungültiger Port: '$UI_PORT' (1–65535 erwartet, z. B. --port 7766)"
    fi
    if ! [[ "$CT_ROOTFS" =~ ^[0-9]+$ ]] || [[ "$CT_ROOTFS" -lt 2 ]]; then
        die "Ungültige Disk-Größe: '$CT_ROOTFS' GB (>= 2 erwartet)"
    fi
    if ! [[ "$CT_CORES" =~ ^[0-9]+$ ]] || [[ "$CT_CORES" -lt 1 ]]; then
        die "Ungültige CPU-Anzahl: '$CT_CORES' (>= 1 erwartet)"
    fi
    if ! [[ "$CT_MEMORY" =~ ^[0-9]+$ ]] || [[ "$CT_MEMORY" -lt 512 ]]; then
        die "Ungültige RAM-Größe: '$CT_MEMORY' MB (>= 512 erwartet)"
    fi
    if ! [[ "$CT_SWAP" =~ ^[0-9]+$ ]]; then
        die "Ungültige Swap-Größe: '$CT_SWAP' MB"
    fi
    if [[ -n "$CT_ID" ]] && ! [[ "$CT_ID" =~ ^[0-9]+$ ]]; then
        die "Ungültige Container-ID: '$CT_ID' (numerisch erwartet)"
    fi
    if ! [[ "$UPSTREAM_REF" =~ ^[A-Za-z0-9._/-]+$ ]]; then
        die "Ungültige Upstream-Referenz: '$UPSTREAM_REF' (Commit-SHA, Branch oder Tag erwartet)"
    fi
    if [[ -n "$TZ_NAME" ]] && ! [[ "$TZ_NAME" =~ ^[A-Za-z0-9_+.-]+(/[A-Za-z0-9_+.-]+)*$ ]]; then
        die "Ungültige Zeitzone: '$TZ_NAME' (z. B. Europe/Berlin)"
    fi
    if [[ "$CT_IP" != "dhcp" && ! "$CT_IP" =~ ^[0-9a-fA-F:.]+/[0-9]+$ ]]; then
        die "Ungültige --ip-Angabe: '$CT_IP' (CIDR wie 192.168.1.50/24 oder 'dhcp' erwartet)"
    fi
    if [[ "$CT_IP" != "dhcp" && -z "$CT_GATEWAY" ]]; then
        die "Statische IP '$CT_IP' verlangt --gateway (z. B. --gateway 192.168.1.1)"
    fi

    validate_config
}

validate_config() {
    if ! [[ "$FRIGATE_URL" =~ ^https?://[^[:space:]]+$ ]]; then
        die "Ungültige Frigate-URL: '$FRIGATE_URL' (http://… oder https://… erwartet, z. B. --frigate-url http://192.168.1.75:5000)"
    fi
    FRIGATE_URL="${FRIGATE_URL%/}"
    if [[ -z "$MQTT_SERVER" || "$MQTT_SERVER" == *[[:space:]]* ]]; then
        die "Ungültiger MQTT-Server: '$MQTT_SERVER' (Hostname oder IP erwartet, z. B. --mqtt-server 192.168.1.75)"
    fi
    if [[ -z "$OBJECT" || ! "$OBJECT" =~ ^[A-Za-z0-9_.-]+$ ]]; then
        die "Ungültiges Objekt: '$OBJECT' (z. B. bird)"
    fi
    if ! [[ "$THRESHOLD" =~ ^[0-9]+(\.[0-9]+)?$ ]] \
        || ! awk -v v="$THRESHOLD" 'BEGIN { exit !(v >= 0 && v <= 1) }'; then
        die "Ungültiger Threshold: '$THRESHOLD' (Zahl zwischen 0 und 1 erwartet, z. B. 0.7)"
    fi
    # Kameras: kommagetrennt, Namen trimmen/validieren
    local IFS=',' c out=""
    local -a raw=()
    read -r -a raw <<< "$CAMERAS"
    for c in "${raw[@]}"; do
        c="${c#"${c%%[![:space:]]*}"}"
        c="${c%"${c##*[![:space:]]}"}"
        [[ -n "$c" ]] || continue
        if ! [[ "$c" =~ ^[A-Za-z0-9_.-]+$ ]]; then
            die "Ungültiger Kameraname: '$c' (erlaubt: Buchstaben, Zahlen, _ . - , kommagetrennt)"
        fi
        [[ -n "$out" ]] && out+=","
        out+="$c"
    done
    [[ -n "$out" ]] || die "Mindestens eine Frigate-Kamera angeben (--cameras birdcam oder interaktiv)."
    CAMERAS="$out"
}

print_help() {
    cat <<'EOF'
🐦 WhosAtMyFeeder – Proxmox-Installer (Frigate-Vogelarten-Sidecar, mmcc-xx/WhosAtMyFeeder)

Installation:   bash -c "$(wget --no-cache --no-cookies --header="Cache-Control: no-cache" -qLO - https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/install/whosatmyfeeder.sh)"

Optionen (hinter dem schließenden Anführungszeichen anhängen, z. B. ... " --id 210):
  --id ID            Container-ID (Default: nächste freie ab 200)
  --hostname NAME    Container-Hostname (Default: whosatmyfeeder)
  --storage NAME     Storage für rootfs (Default: automatisch – Thin-Pool zuerst)
  --rootfs GB        Disk-Größe (Default: 10 – python:3.8 + Wheels + Modell/DB)
  --cores N          vCPUs (Default: 2)
  --memory MB        RAM (Default: 2048)
  --swap MB          Swap (Default: 1024)
  --bridge BR        Netzwerk-Bridge (Default: vmbr0)
  --ip CIDR          Statt DHCP, z. B. 192.168.1.50/24 (+ --gateway 192.168.1.1)
  --gateway GW       Gateway für statische IP
  --password PW      Root-Passwort (Default: automatisch generiert)
  --sshkey PFAD      Public-Key-Datei oder URL – ssh-key-Login als root im CT
  --port PORT        Web-UI-Port auf dem Host (Default: 7766)
  --tz ZONE          Zeitzone (Default: Host-Zeitzone, sonst Europe/Berlin)
  --frigate-url URL  Frigate-URL, z. B. http://192.168.1.75:5000
  --mqtt-server HST  MQTT-Broker-Host, den Frigate nutzt (z. B. 192.168.1.75)
  --mqtt-user USER   MQTT-Benutzername (impliziert Authentifizierung)
  --mqtt-password PW MQTT-Passwort        (impliziert Authentifizierung)
  --mqtt-no-auth     MQTT ohne Benutzer/Passwort (Default ohne --mqtt-user/-password)
  --cameras LISTE    Frigate-Kameranamen, kommagetrennt (Default: birdcam)
  --object OBJ       Frigate-Objekt (Default: bird – Upstream klassifiziert Vögel)
  --threshold N      Klassifikations-Threshold 0–1 (Default: 0.7)
  --version REF      Upstream-Commit/Branch/Tag (Default: gepinnter Commit 787c6656)
  --privileged       Privileged Container (NICHT empfohlen – mehr Host-Angriffsfläche)
  --force            Vorhandenen Container mit gleichem Hostname löschen und neu anlegen
  --yes / -y         Rückfragen/Config-Prompts überspringen (Default-Werte verwenden)
  --non-interactive  Wie --yes (Automation ohne TTY)
  --update           WhosAtMyFeeder im bestehenden Container aktualisieren
                     (Config + SQLite-Daten bleiben erhalten; Config-Flags überschreiben gezielt)
  --uninstall        Container stoppen und löschen (ALLE Daten inkl. DB gehen verloren!)
  --status           Status, Config-Übersicht, Service und Web-UI anzeigen
  --debug            Vollständiges bash -x-Trace

  Modus:  Install (Default) / --update / --uninstall / --status / --debug
EOF
}

# ── Interaktion (nur TTY, nicht bei --yes/--non-interactive) ───────────────
ask_value() { # prompt default varname
    local prompt=$1 default=$2 __var=$3 answer=""
    if [[ -n "$default" ]]; then
        read -erp "${prompt} [${default}]: " answer || answer=""
    else
        read -erp "${prompt}: " answer || answer=""
    fi
    printf -v "$__var" '%s' "${answer:-$default}"
}

ask_yes_no() { # prompt default y|n
    local prompt=$1 default=${2:-n} answer=""
    read -r -p "${prompt} [j/N]: " answer || answer=""
    answer=${answer:-$default}
    [[ "$answer" =~ ^[jJyY]$ ]]
}

detect_interactive() {
    INTERACTIVE=false
    if ! $ASSUME_YES && ! $NON_INTERACTIVE && [[ -t 0 ]]; then
        INTERACTIVE=true
    fi
}

prompt_config() {
    if ! $INTERACTIVE; then
        if [[ "$FRIGATE_URL" == "http://192.168.1.75:5000" || "$MQTT_SERVER" == "192.168.1.75" ]]; then
            warn "Keine interaktive Eingabe – Config nutzt die Upstream-Beispielwerte (Frigate http://192.168.1.75:5000, MQTT 192.168.1.75)."
            warn "Bitte nach der Installation anpassen: pct enter <CTID> → /opt/whosatmyfeeder/config/config.yml, dann 'docker compose restart'."
        fi
        return 0
    fi

    header "🐦 Frigate-/MQTT-Konfiguration"
    info "WhosAtMyFeeder ist ein Sidecar von Frigate (bird-Objekt + Snapshots + MQTT)."
    if ! $FRIGATE_URL_SET; then
        ask_value "Frigate-URL (z. B. http://192.168.1.75:5000)" "$FRIGATE_URL" FRIGATE_URL
    fi
    if ! $MQTT_SERVER_SET; then
        ask_value "MQTT-Broker-Host (den Frigate nutzt)" "$MQTT_SERVER" MQTT_SERVER
    fi
    if ! $MQTT_AUTH_SET; then
        if ask_yes_no "MQTT mit Benutzername/Passwort?" n; then
            MQTT_AUTH=true
        else
            MQTT_AUTH=false
        fi
    fi
    if $MQTT_AUTH; then
        if ! $MQTT_USER_SET; then
            ask_value "MQTT-Benutzername" "$MQTT_USER" MQTT_USER
        fi
        if ! $MQTT_PASSWORD_SET; then
            ask_value "MQTT-Passwort" "$MQTT_PASSWORD" MQTT_PASSWORD
        fi
    fi
    if ! $CAMERAS_SET; then
        ask_value "Frigate-Kameras (kommagetrennt)" "$CAMERAS" CAMERAS
    fi
    if ! $OBJECT_SET; then
        ask_value "Frigate-Objekt" "$OBJECT" OBJECT
    fi
    if ! $THRESHOLD_SET; then
        ask_value "Klassifikations-Threshold (0–1)" "$THRESHOLD" THRESHOLD
    fi
    validate_config
}

prompt_ct_settings() {
    $INTERACTIVE || return 0
    header "🛠️  Container-Einstellungen"

    local auto_id
    auto_id=$(find_free_id)
    while true; do
        ask_value "Container-ID" "${CT_ID:-$auto_id}" CT_ID
        if [[ "$CT_ID" =~ ^[0-9]+$ ]] && ((CT_ID >= 100 && CT_ID <= 999999999)); then
            break
        fi
        warn "Container-ID muss eine Zahl zwischen 100 und 999999999 sein."
    done
    while true; do
        ask_value "CPU-Kerne" "$CT_CORES" CT_CORES
        if [[ "$CT_CORES" =~ ^[0-9]+$ ]] && ((CT_CORES >= 1)); then break; fi
        warn "CPU-Kerne: Zahl >= 1 erwartet."
    done
    while true; do
        ask_value "RAM in MB" "$CT_MEMORY" CT_MEMORY
        if [[ "$CT_MEMORY" =~ ^[0-9]+$ ]] && ((CT_MEMORY >= 512)); then break; fi
        warn "RAM: Zahl >= 512 MB erwartet."
    done
    while true; do
        ask_value "Disk in GB" "$CT_ROOTFS" CT_ROOTFS
        if [[ "$CT_ROOTFS" =~ ^[0-9]+$ ]] && ((CT_ROOTFS >= 2)); then break; fi
        warn "Disk: Zahl >= 2 GB erwartet."
    done
    if ask_yes_no "Unprivileged Container (empfohlen)?" j; then
        UNPRIV=1
    else
        UNPRIV=0
        warn "Privileged Container: mehr Rechte im Host-Kernel – nur wenn die App es zwingend braucht."
    fi
    local ip_in=""
    [[ "$CT_IP" != "dhcp" ]] && ip_in="$CT_IP"
    while true; do
        ask_value "Statische IP (CIDR, leer = DHCP)" "$ip_in" CT_IP
        if [[ -z "$CT_IP" ]]; then
            CT_IP="dhcp"
            break
        fi
        if [[ "$CT_IP" =~ ^[0-9a-fA-F:.]+/[0-9]+$ ]]; then
            break
        fi
        warn "Ungültige IP-Angabe – CIDR wie 192.168.1.50/24 oder leer für DHCP."
        ip_in="$CT_IP"
    done
    if [[ "$CT_IP" != "dhcp" ]]; then
        while [[ -z "$CT_GATEWAY" ]]; do
            ask_value "Gateway (z. B. 192.168.1.1)" "${CT_GATEWAY:-}" CT_GATEWAY
            [[ -n "$CT_GATEWAY" ]] || warn "Gateway ist für eine statische IP erforderlich."
        done
    fi
    if [[ -z "$CT_PASSWORD" ]]; then
        local pw=""
        read -rsp "Root-Passwort für den Container (leer = automatisch generieren): " pw || pw=""
        echo
        CT_PASSWORD="$pw"
    fi
}

# ── In-Container-Setup-Script (idempotent) ─────────────────────────────────
# ACHTUNG: QUOTETER Heredoc ('INNEREOF') – nichts wird vom HOST-Script expandiert.
# Alle Werte kommen als Umgebungsvariablen via `pct exec -- env …` in den Container.
write_inner_script() {
    cat > "$TMP_DIR/setup-inner.sh" <<'INNEREOF'
#!/usr/bin/env bash
# =============================================================================
# WhosAtMyFeeder In-Container-Setup (idempotent – safe für Update & Re-Run)
# Variablen via env: APP_DIR, UPSTREAM_REPO, UPSTREAM_REF, UI_PORT, WEBUI_PORT,
#                    TZ_IN, WRITE_CONFIG, FRIGATE_URL_IN, MQTT_SERVER_IN,
#                    MQTT_AUTH_IN, MQTT_USER_IN, MQTT_PASS_IN, CAMERAS_IN,
#                    OBJECT_IN, THRESHOLD_IN, HOST_DNS
# =============================================================================
set -Eeuo pipefail
trap 'echo "✘ Setup-Fehler: exit $? in Zeile $LINENO: $BASH_COMMAND" >&2' ERR
export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C   # verhindert perl/locale-Warnungen im frischen Debian-CT

err(){ echo "✘ $1" >&2; }
ok(){ echo "✔ $1"; }
warn(){ echo "⚠ $1"; }
die(){ err "$1"; exit 1; }

: "${APP_DIR:?APP_DIR fehlt (env)}"
: "${UPSTREAM_REPO:?UPSTREAM_REPO fehlt (env)}"
: "${UPSTREAM_REF:?UPSTREAM_REF fehlt (env)}"
: "${UI_PORT:?UI_PORT fehlt (env)}"
: "${WEBUI_PORT:?WEBUI_PORT fehlt (env)}"
: "${UI_RAW_BASE:?UI_RAW_BASE fehlt (env)}"

echo ">>> Abhängigkeiten (curl, git) sicherstellen ..."
need_apt=0
if ! command -v curl >/dev/null 2>&1; then need_apt=1; fi
if ! command -v git  >/dev/null 2>&1; then need_apt=1; fi
if ! [[ -f /etc/ssl/certs/ca-certificates.crt ]]; then need_apt=1; fi
if [[ "$need_apt" == "1" ]]; then
    apt-get update -qq
    apt-get install -y -qq curl ca-certificates git >/dev/null
fi

echo ">>> DNS festschreiben (DHCP-DNS des Netzes ist unzuverlässig) ..."
mkdir -p /etc/dhcp/dhclient-enter-hooks.d
printf '# WhosAtMyFeeder: resolv.conf nicht von DHCP überschreiben lassen\nmake_resolv_conf() { :; }\n' > /etc/dhcp/dhclient-enter-hooks.d/no-dns
printf 'domain home.arpa\nsearch home.arpa\nnameserver %s\nnameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 9.9.9.9\n' "${HOST_DNS:-1.1.1.1}" > /etc/resolv.conf

echo ">>> Docker installieren / prüfen ..."
if ! command -v docker >/dev/null 2>&1; then
    curl -fsSL --retry 3 "https://get.docker.com" -o /tmp/get-docker.sh
    sh /tmp/get-docker.sh >/dev/null 2>&1 || sh /tmp/get-docker.sh
else
    echo "    Docker bereits vorhanden: $(docker --version 2>/dev/null || echo 'unbekannt')"
fi
if ! docker compose version >/dev/null 2>&1; then
    die "docker compose (v2-Plugin) fehlt – get.docker.com hätte es installieren müssen.\n  Debug: docker --version; ls /usr/libexec/docker/cli-plugins/"
fi
systemctl enable docker >/dev/null 2>&1 || true
if ! docker info >/dev/null 2>&1; then
    systemctl start docker
    for _ in $(seq 1 30); do
        if docker info >/dev/null 2>&1; then break; fi
        sleep 1
    done
    docker info >/dev/null 2>&1 || die "Docker-Daemon startet nicht.\n  Debug: journalctl -u docker -e"
fi

echo ">>> Upstream-Quelle holen (${UPSTREAM_REPO} @ ${UPSTREAM_REF}) ..."
mkdir -p "$APP_DIR"
SRC_DIR="$APP_DIR/src"
if [[ ! -d "$SRC_DIR/.git" ]]; then
    git clone "$UPSTREAM_REPO" "$SRC_DIR"
else
    git -C "$SRC_DIR" remote set-url origin "$UPSTREAM_REPO"
    git -C "$SRC_DIR" fetch --tags --force origin \
        '+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*'
fi
if ! git -C "$SRC_DIR" checkout -f "$UPSTREAM_REF" 2>/dev/null; then
    git -C "$SRC_DIR" fetch --force origin "$UPSTREAM_REF" \
        || die "Upstream-Referenz '$UPSTREAM_REF' konnte nicht geholt werden.\n  Debug: git -C $SRC_DIR fetch origin $UPSTREAM_REF"
    git -C "$SRC_DIR" checkout -f FETCH_HEAD
fi
git -C "$SRC_DIR" reset --hard HEAD >/dev/null 2>&1 || true
git -C "$SRC_DIR" clean -fd >/dev/null 2>&1 || true
REF_SHORT=$(git -C "$SRC_DIR" rev-parse --short=7 HEAD)
echo "    Upstream-Commit: ${REF_SHORT}"
for f in Dockerfile requirements.txt speciesid.py webui.py queries.py model.tflite birdnames.db config/config.yml; do
    [[ -e "$SRC_DIR/$f" ]] || die "Upstream-Quelle unvollständig – '$f' fehlt in ${SRC_DIR} (Referenz ${UPSTREAM_REF})."
done
# OpenCV-Wheel braucht zusaetzlich libgl1 + libglib2.0-0 (Upstream-Dockerfile
# installiert nur ffmpeg libsm6 libxext6). Idempotenter Patch auf die gepinnte
# Upstream-Dockerfile-Zeile; bei geaendertem Upstream-Stand ein No-op.
if grep -q 'apt-get install ffmpeg libsm6 libxext6' "$SRC_DIR/Dockerfile" \
    && ! grep -q 'libgl1' "$SRC_DIR/Dockerfile"; then
    sed -i 's/apt-get install ffmpeg libsm6 libxext6/apt-get install ffmpeg libsm6 libxext6 libgl1 libglib2.0-0/' "$SRC_DIR/Dockerfile"
    echo "    Dockerfile: libgl1 + libglib2.0-0 ergänzt (OpenCV-Laufzeitabhängigkeit)"
fi
echo ">>> Erweiterte UI einbauen (Settings, Galerie, Statistik, Archiv, Benachrichtigungen, HA) ..."
mkdir -p "$SRC_DIR/templates"
fetch_ui_file() {
    local rel="$1" label="$2"
    curl -fsSL --retry 3 -H 'Cache-Control: no-cache' \
        "$UI_RAW_BASE/$rel" -o "$SRC_DIR/$rel" \
        || die "${label} konnte nicht geladen werden ($UI_RAW_BASE/$rel).\n  Debug: curl -fsSL $UI_RAW_BASE/$rel"
}
fetch_ui_file "settings_routes.py" "Settings-UI"
fetch_ui_file "wamf_core.py" "Erweiterungs-Kernmodul"
fetch_ui_file "wamf_archive.py" "Archiv-Modul"
fetch_ui_file "wamf_notify.py" "Benachrichtigungs-Modul"
fetch_ui_file "wamf_ha.py" "Home-Assistant-Modul"
fetch_ui_file "wamf_worker.py" "Hintergrund-Worker"
fetch_ui_file "wamf_stats.py" "Statistik-Modul"
fetch_ui_file "wamf_diag.py" "Diagnose-Modul"
fetch_ui_file "wamf_backup.py" "Backup-Modul"
fetch_ui_file "birdnames_de.json" "Deutsche Vogelnamen"
fetch_ui_file "templates/settings.html" "Settings-Template"
fetch_ui_file "templates/gallery.html" "Galerie-Template"
fetch_ui_file "templates/stats.html" "Statistik-Template"
fetch_ui_file "templates/diagnose.html" "Diagnose-Template"
fetch_ui_file "templates/species.html" "Arten-Verlauf-Template"
fetch_ui_file "templates/backup.html" "Backup-Template"
# webui.py: Blueprints importieren und registrieren (idempotent)
if ! grep -q 'from settings_routes import' "$SRC_DIR/webui.py"; then
    sed -i '/^app = Flask(__name__)$/i from settings_routes import settings_bp, gallery_bp, stats_bp, diag_bp, backup_bp' "$SRC_DIR/webui.py"
elif ! grep -q 'diag_bp' "$SRC_DIR/webui.py" || ! grep -q 'backup_bp' "$SRC_DIR/webui.py"; then
    # Falls eine frühere Version nur settings_bp/gallery_bp/(stats_bp) importiert hat
    sed -i -E 's/^from settings_routes import .*$/from settings_routes import settings_bp, gallery_bp, stats_bp, diag_bp, backup_bp/' "$SRC_DIR/webui.py"
fi
grep -q 'from settings_routes import settings_bp, gallery_bp, stats_bp, diag_bp, backup_bp' "$SRC_DIR/webui.py" \
    || die "webui.py-Patch (Blueprint-Import) fehlgeschlagen."
for bp in settings_bp gallery_bp stats_bp diag_bp backup_bp; do
    if ! grep -q "app.register_blueprint($bp)" "$SRC_DIR/webui.py"; then
        sed -i "/^app = Flask(__name__)$/a app.register_blueprint($bp)" "$SRC_DIR/webui.py"
    fi
    grep -q "app.register_blueprint($bp)" "$SRC_DIR/webui.py" \
        || die "webui.py-Patch ($bp) fehlgeschlagen."
done
# base.html: Nav-Links "Einstellungen", "Galerie" und "Statistik" ergänzen (idempotent)
if ! grep -q 'settings.settings' "$SRC_DIR/templates/base.html"; then
    sed -i "s|<ul class=\"navbar-nav me-auto mb-2 mb-lg-0\">|<ul class=\"navbar-nav me-auto mb-2 mb-lg-0\"><li class=\"nav-item\"><a class=\"nav-link\" href=\"{{ url_for('settings.settings') }}\">⚙️ Einstellungen</a></li>|" "$SRC_DIR/templates/base.html"
    grep -q 'settings.settings' "$SRC_DIR/templates/base.html" || die "base.html-Patch (Einstellungen-Navlink) fehlgeschlagen."
fi
if ! grep -q 'gallery.gallery' "$SRC_DIR/templates/base.html"; then
    sed -i "s|⚙️ Einstellungen</a></li>|⚙️ Einstellungen</a></li><li class=\"nav-item\"><a class=\"nav-link\" href=\"{{ url_for('gallery.gallery') }}\">🖼️ Galerie</a></li>|" "$SRC_DIR/templates/base.html"
    grep -q 'gallery.gallery' "$SRC_DIR/templates/base.html" || die "base.html-Patch (Galerie-Navlink) fehlgeschlagen."
fi
if ! grep -q 'stats.stats' "$SRC_DIR/templates/base.html"; then
    sed -i "s|🖼️ Galerie</a></li>|🖼️ Galerie</a></li><li class=\"nav-item\"><a class=\"nav-link\" href=\"{{ url_for('stats.stats') }}\">📊 Statistik</a></li>|" "$SRC_DIR/templates/base.html"
    grep -q 'stats.stats' "$SRC_DIR/templates/base.html" || die "base.html-Patch (Statistik-Navlink) fehlgeschlagen."
fi
if ! grep -q 'diag.diagnose' "$SRC_DIR/templates/base.html"; then
    sed -i "s|📊 Statistik</a></li>|📊 Statistik</a></li><li class=\"nav-item\"><a class=\"nav-link\" href=\"{{ url_for('diag.diagnose') }}\">🩺 Diagnose</a></li>|" "$SRC_DIR/templates/base.html"
    grep -q 'diag.diagnose' "$SRC_DIR/templates/base.html" || die "base.html-Patch (Diagnose-Navlink) fehlgeschlagen."
fi
if ! grep -q 'backup.backup_page' "$SRC_DIR/templates/base.html"; then
    sed -i "s|🩺 Diagnose</a></li>|🩺 Diagnose</a></li><li class=\"nav-item\"><a class=\"nav-link\" href=\"{{ url_for('backup.backup_page') }}\">💾 Backup</a></li>|" "$SRC_DIR/templates/base.html"
    grep -q 'backup.backup_page' "$SRC_DIR/templates/base.html" || die "base.html-Patch (Backup-Navlink) fehlgeschlagen."
fi
# Dockerfile: alle Erweiterungsmodule + deutsche Namen mit ins Image kopieren (idempotent)
for f in settings_routes.py wamf_core.py wamf_archive.py wamf_notify.py wamf_ha.py wamf_worker.py wamf_stats.py wamf_diag.py wamf_backup.py birdnames_de.json; do
    if ! grep -q "^COPY $f \.$" "$SRC_DIR/Dockerfile"; then
        sed -i "/^COPY queries.py \.$/a COPY $f ." "$SRC_DIR/Dockerfile"
    fi
    grep -q "^COPY $f \.$" "$SRC_DIR/Dockerfile" || die "Dockerfile-Patch ($f) fehlgeschlagen."
done
# speciesid.py: Hintergrund-Worker (Archiv, Benachrichtigungen, HA) starten (idempotent)
if ! grep -q 'from wamf_worker import start_worker' "$SRC_DIR/speciesid.py"; then
    sed -i '/^from queries import get_common_name$/a from wamf_worker import start_worker' "$SRC_DIR/speciesid.py"
fi
grep -q 'from wamf_worker import start_worker' "$SRC_DIR/speciesid.py" \
    || die "speciesid.py-Patch (Worker-Import) fehlgeschlagen."
if ! grep -q 'start_worker()' "$SRC_DIR/speciesid.py"; then
    sed -i 's/^    load_config()$/    load_config()\n    start_worker()/' "$SRC_DIR/speciesid.py"
fi
grep -q 'start_worker()' "$SRC_DIR/speciesid.py" \
    || die "speciesid.py-Patch (Worker-Start) fehlgeschlagen."
# queries.py: deutsche Vogelnamen für Dashboard/Untertitel (idempotent)
if ! grep -q 'from wamf_core import display_name' "$SRC_DIR/queries.py"; then
    sed -i '1i from wamf_core import display_name as _wamf_display_name' "$SRC_DIR/queries.py"
fi
if ! grep -q '_wamf_display_name(scientific_name' "$SRC_DIR/queries.py"; then
    sed -i 's/return result\[0\]/return _wamf_display_name(scientific_name, result[0])/' "$SRC_DIR/queries.py"
    sed -i 's/return "No common name found\."/return _wamf_display_name(scientific_name, "No common name found.")/' "$SRC_DIR/queries.py"
fi
grep -q '_wamf_display_name(scientific_name, result\[0\])' "$SRC_DIR/queries.py" \
    || die "queries.py-Patch (deutsche Namen) fehlgeschlagen."
ok "Settings-/Galerie-UI eingebaut (/settings, /gallery)"
ok "Statistik, Archiv, Benachrichtigungen, deutsche Namen & HA-Discovery eingebaut (/stats)"
ok "Upstream-Quelle bereit (${REF_SHORT})"

echo ">>> Config & Datenverzeichnis vorbereiten ..."
mkdir -p "$APP_DIR/config" "$APP_DIR/data"

yaml_sq() {
    # YAML Single-Quoted-Scalar: nur ' muss verdoppelt werden
    local s=${1//\'/\'\'}
    printf "'%s'" "$s"
}

write_default_extras() {
    cat <<'EXTRASEOF'
ui:
  german_names: true
archive:
  enabled: true
  max_mb: 200
homeassistant:
  enabled: true
  discovery_prefix: 'homeassistant'
notifications:
  notify_new_species: true
  digest: 'off'
  digest_time: '20:00'
  digest_weekday: 6
  ntfy_url: ''
  ntfy_token: ''
  telegram_bot_token: ''
  telegram_chat_id: ''
  discord_webhook_url: ''
  smtp_host: ''
  smtp_port: 587
  smtp_username: ''
  smtp_password: ''
  smtp_from: ''
  smtp_to: ''
  smtp_tls: true
EXTRASEOF
}

# Bestehende Zusatz-Bereiche (ui/archive/homeassistant/notifications) beim
# Neuschreiben der Config (--update mit Config-Flags) erhalten.
existing_extra=""
if [[ -f "$APP_DIR/config/config.yml" ]]; then
    existing_extra=$(awk '
        /^[^[:space:]#][^:]*:/ {
            key=$1; sub(/:.*/, "", key);
            keep = (key == "ui" || key == "archive" || key == "notifications" || key == "homeassistant");
        }
        keep { print }
    ' "$APP_DIR/config/config.yml")
fi

if [[ "${WRITE_CONFIG:-0}" == "1" || ! -f "$APP_DIR/config/config.yml" ]]; then
    echo "    schreibe $APP_DIR/config/config.yml"
    mqtt_auth_bool="false"
    case "${MQTT_AUTH_IN:-false}" in
        1|true|TRUE|yes|YES|ja|JA|on|ON) mqtt_auth_bool="true" ;;
    esac
    cams_out=""
    IFS=',' read -r -a _cams <<< "${CAMERAS_IN:-birdcam}"
    for _c in "${_cams[@]}"; do
        _c="${_c#"${_c%%[![:space:]]*}"}"
        _c="${_c%"${_c##*[![:space:]]}"}"
        [[ -n "$_c" ]] || continue
        cams_out+="    - $(yaml_sq "$_c")"$'\n'
    done
    [[ -n "$cams_out" ]] || cams_out="    - 'birdcam'"$'\n'
    cat > "$APP_DIR/config/config.yml" <<CFGEOF
frigate:
  frigate_url: $(yaml_sq "${FRIGATE_URL_IN:-http://192.168.1.75:5000}")
  mqtt_server: $(yaml_sq "${MQTT_SERVER_IN:-192.168.1.75}")
  mqtt_auth: ${mqtt_auth_bool}
  mqtt_username: $(yaml_sq "${MQTT_USER_IN:-username}")
  mqtt_password: $(yaml_sq "${MQTT_PASS_IN:-password}")
  main_topic: 'frigate'
  camera:
${cams_out}  object: $(yaml_sq "${OBJECT_IN:-bird}")
classification:
  model: 'model.tflite'
  threshold: ${THRESHOLD_IN:-0.7}
webui:
  port: 7766
  host: 0.0.0.0
CFGEOF
    if [[ -n "$existing_extra" ]]; then
        printf '%s\n' "$existing_extra" >> "$APP_DIR/config/config.yml"
    else
        write_default_extras >> "$APP_DIR/config/config.yml"
    fi
    chmod 600 "$APP_DIR/config/config.yml"
fi

# Idempotente Migration: fehlende neue Bereiche an bestehende Config anhängen
# (z. B. nach --update ohne Config-Flags bleibt die alte Config erhalten).
cfg_file="$APP_DIR/config/config.yml"
if [[ -f "$cfg_file" ]]; then
    migrated=0
    ensure_cfg_newline() {
        if [[ -s "$cfg_file" && -n "$(tail -c 1 "$cfg_file")" ]]; then
            printf '\n' >> "$cfg_file"
        fi
    }
    if ! grep -q '^ui:' "$cfg_file"; then
        ensure_cfg_newline
        printf "ui:\n  german_names: true\n" >> "$cfg_file"
        migrated=1
    fi
    if ! grep -q '^archive:' "$cfg_file"; then
        ensure_cfg_newline
        printf "\narchive:\n  enabled: true\n  max_mb: 200\n" >> "$cfg_file"
        migrated=1
    fi
    if ! grep -q '^homeassistant:' "$cfg_file"; then
        ensure_cfg_newline
        printf "\nhomeassistant:\n  enabled: true\n  discovery_prefix: 'homeassistant'\n" >> "$cfg_file"
        migrated=1
    fi
    if ! grep -q '^notifications:' "$cfg_file"; then
        ensure_cfg_newline
        printf "\nnotifications:\n  notify_new_species: true\n  digest: 'off'\n  digest_time: '20:00'\n  digest_weekday: 6\n  ntfy_url: ''\n  ntfy_token: ''\n  telegram_bot_token: ''\n  telegram_chat_id: ''\n  discord_webhook_url: ''\n  smtp_host: ''\n  smtp_port: 587\n  smtp_username: ''\n  smtp_password: ''\n  smtp_from: ''\n  smtp_to: ''\n  smtp_tls: true\n" >> "$cfg_file"
        migrated=1
    fi
    if [[ "$migrated" == "1" ]]; then
        chmod 600 "$cfg_file"
        echo "    Config um neue Bereiche ergänzt (ui, archive, homeassistant, notifications)"
    fi
fi

echo ">>> Compose-Datei schreiben (Build aus ./src, Port ${UI_PORT}:${WEBUI_PORT}) ..."
cat > "$APP_DIR/docker-compose.yaml" <<COMPEOF
name: whosatmyfeeder

services:
  whosatmyfeeder:
    build:
      context: ./src
      dockerfile: Dockerfile
    image: whosatmyfeeder:${REF_SHORT}
    container_name: whosatmyfeeder
    restart: unless-stopped
    volumes:
      - ./config:/config
      - ./data:/data
    ports:
      - "${UI_PORT}:${WEBUI_PORT}"
    environment:
      - TZ=${TZ_IN:-Europe/Berlin}
COMPEOF

echo ">>> Compose-Konfiguration validieren ..."
docker compose --project-directory "$APP_DIR" config -q || die "docker compose config meldet Fehler (Compose-Datei prüfen).\n  Debug: cd $APP_DIR && docker compose config"

echo ">>> systemd-Unit 'whosatmyfeeder' schreiben (Restart=always) ..."
cat > /etc/systemd/system/whosatmyfeeder.service <<'UNITEOF'
[Unit]
Description=WhosAtMyFeeder (Frigate bird species sidecar, docker compose)
Wants=network-online.target
After=network-online.target docker.service
Requires=docker.service

[Service]
Type=simple
WorkingDirectory=/opt/whosatmyfeeder
ExecStartPre=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder build
ExecStart=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder up --remove-orphans
ExecStop=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder stop
Restart=always
RestartSec=15
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl daemon-reload
systemctl enable whosatmyfeeder >/dev/null 2>&1 || true

echo ">>> Laufenden Stack stoppen ..."
systemctl stop whosatmyfeeder >/dev/null 2>&1 || true
docker compose --project-directory "$APP_DIR" down --remove-orphans >/dev/null 2>&1 || true

echo ">>> App-Image bauen (offizielles Dockerfile, python:3.8 + TFLite, amd64/arm64) ..."
# Kein Build im Vorbeigehen: python:3.8-Basis + pip-Wheels (numpy/opencv/
# tflite-support) brauchen Netz zu Docker Hub/PyPI; Transient-Retries.
build_ok=0
for attempt in 1 2 3; do
    if docker compose --project-directory "$APP_DIR" build; then
        build_ok=1
        break
    fi
    echo "    Build-Versuch ${attempt}/3 fehlgeschlagen – warte 10 s und retry ..."
    sleep 10
done
if [[ "$build_ok" -ne 1 ]]; then
    die "docker compose build nach 3 Versuchen fehlgeschlagen.\n  Debug: cd $APP_DIR && docker compose build\n  (Exit 137 = OOM: CT-RAM erhöhen, z. B. --memory 3072; sonst DNS/Firewall zu docker.io/pypi.org prüfen)"
fi
ok "App-Image whosatmyfeeder:${REF_SHORT} gebaut"

echo ">>> Stack starten (docker compose up -d --force-recreate) ..."
docker compose --project-directory "$APP_DIR" up -d --force-recreate

echo ">>> systemd-Service starten (übernimmt den laufenden Stack) ..."
systemctl start whosatmyfeeder

echo ">>> Warte auf Web-UI (http://127.0.0.1:${UI_PORT}/) ..."
WEB_OK=""
code="000"
for _ in $(seq 1 90); do
    code=$(curl -s -o /dev/null --max-time 3 -w '%{http_code}' \
           "http://127.0.0.1:${UI_PORT}/" || true)
    if [[ "$code" =~ ^[23][0-9][0-9]$ ]]; then
        WEB_OK=1
        break
    fi
    sleep 2
done
if [[ -z "$WEB_OK" ]]; then
    die "Web-UI antwortet nicht (letzter HTTP-Code: ${code:-keiner}).\n  Debug: cd $APP_DIR && docker compose ps -a && docker compose logs --tail 80\n  (TFLite-Modell braucht beim ersten Start einige Sekunden CPU; sonst Log auf Fehler prüfen)"
fi
ok "Web-UI antwortet (HTTP ${code})"

echo ">>> MQTT-Verbindung prüfen (nicht-blockierend) ..."
mqtt_log=$(docker compose --project-directory "$APP_DIR" logs --tail 200 whosatmyfeeder 2>/dev/null || true)
if grep -q "MQTT Connected" <<<"$mqtt_log"; then
    ok "MQTT verbunden – Frigate-Events können verarbeitet werden"
else
    warn "MQTT-Verbindung (noch) nicht bestätigt – App läuft, aber ohne MQTT-Broker kommen keine Vogel-Erkennungen an."
    warn "Frigate-URL/MQTT-Server/MQTT-Auth in $APP_DIR/config/config.yml prüfen und 'docker compose restart' ausführen."
fi

echo ">>> Aufräumen ..."
rm -f /tmp/get-docker.sh

echo ">>> Setup abgeschlossen."
INNEREOF
}

run_inner_setup() {
    local ct_id="$1"
    header "⚙️  Installiere WhosAtMyFeeder im Container $ct_id"

    local host_dns
    host_dns=$(grep -h '^nameserver' /etc/resolv.conf 2>/dev/null \
               | awk '{print $2}' | grep -v '^127\.' | head -1 || true)

    local tz_in="$TZ_NAME"
    if [[ -z "$tz_in" ]]; then
        if [[ -r /etc/timezone ]]; then
            tz_in=$(tr -d '[:space:]' < /etc/timezone)
        elif [[ -L /etc/localtime ]]; then
            tz_in=$(readlink /etc/localtime | sed 's#.*/zoneinfo/##')
        fi
    fi
    [[ -n "$tz_in" ]] || tz_in="Europe/Berlin"
    if ! [[ "$tz_in" =~ ^[A-Za-z0-9_+.-]+(/[A-Za-z0-9_+.-]+)*$ ]]; then
        warn "Host-Zeitzone '${tz_in}' ungültig – nutze Europe/Berlin"
        tz_in="Europe/Berlin"
    fi

    write_inner_script
    pct push "$ct_id" "$TMP_DIR/setup-inner.sh" /root/setup-inner.sh
    # Variablen via env in den Container (kein Expansion-Heredoc → keine
    # Escaping-Gruben). set -o pipefail: ein Crash im Inner-Script darf nicht
    # durch `tee` maskiert werden.
    if ! pct exec "$ct_id" -- env \
        APP_DIR="$APP_DIR" \
        UPSTREAM_REPO="$UPSTREAM_REPO_URL" \
        UPSTREAM_REF="$UPSTREAM_REF" \
        UI_PORT="$UI_PORT" \
        WEBUI_PORT="$WEBUI_PORT" \
        TZ_IN="$tz_in" \
        WRITE_CONFIG="$WRITE_CONFIG" \
        FRIGATE_URL_IN="$FRIGATE_URL" \
        MQTT_SERVER_IN="$MQTT_SERVER" \
        MQTT_AUTH_IN="$MQTT_AUTH" \
        MQTT_USER_IN="$MQTT_USER" \
        MQTT_PASS_IN="$MQTT_PASSWORD" \
        CAMERAS_IN="$CAMERAS" \
        OBJECT_IN="$OBJECT" \
        THRESHOLD_IN="$THRESHOLD" \
        HOST_DNS="${host_dns:-1.1.1.1}" \
        UI_RAW_BASE="$UI_RAW_BASE" \
        bash -c 'set -o pipefail; bash /root/setup-inner.sh 2>&1 | tee /var/log/whosatmyfeeder-setup.log'; then
        err "In-Container-Setup fehlgeschlagen – Details im Log oben (Setup-Log: /var/log/whosatmyfeeder-setup.log)."
        return 1
    fi
}

# ── Verifikation ───────────────────────────────────────────────────────────
verify_installation() {
    local ct_id="$1" tries=0 code=""

    header "✅ Verifikation"

    local active=false
    while true; do
        if pct exec "$ct_id" -- systemctl is-active --quiet whosatmyfeeder 2>/dev/null; then
            active=true
            break
        fi
        tries=$((tries + 1))
        if [[ $tries -ge 30 ]]; then
            break
        fi
        sleep 1
    done
    if $active; then
        ok "Service whosatmyfeeder läuft (systemctl is-active)"
    else
        die "Service whosatmyfeeder läuft nicht.\n  Debug: pct exec $ct_id -- journalctl -u whosatmyfeeder -e && pct exec $ct_id -- systemctl status whosatmyfeeder"
    fi

    local ps_out=""
    ps_out=$(pct exec "$ct_id" -- docker compose --project-directory "$APP_DIR" ps --format '{{.Service}} {{.State}}' 2>/dev/null || true)
    if grep -q '^whosatmyfeeder ' <<<"$ps_out"; then
        ok "Compose-Service läuft ($(echo "$ps_out" | tr '\n' ' ' | sed 's/ $//'))"
    else
        die "Compose-Service whosatmyfeeder fehlt oder ist nicht hochgekommen (ps: ${ps_out:-leer}).\n  Debug: pct exec $ct_id -- docker compose --project-directory $APP_DIR ps -a\n  Logs:  pct exec $ct_id -- docker compose --project-directory $APP_DIR logs --tail 60"
    fi

    tries=0
    code="000"
    while true; do
        code=$(pct exec "$ct_id" -- curl -s -o /dev/null --max-time 3 -w '%{http_code}' \
               "http://127.0.0.1:${UI_PORT}/" || true)
        if [[ "$code" =~ ^[23][0-9][0-9]$ ]]; then
            ok "Web-UI antwortet (HTTP ${code} auf Port ${UI_PORT})"
            break
        fi
        tries=$((tries + 1))
        if [[ $tries -ge 30 ]]; then
            die "Web-UI antwortet nicht (letzter HTTP-Code: ${code:-unbekannt}).\n  Debug: pct exec $ct_id -- docker compose --project-directory $APP_DIR logs --tail 80"
        fi
        sleep 2
    done

    local ct_ip="" host_code=""
    ct_ip=$(get_ct_ip "$ct_id")
    if [[ -n "$ct_ip" ]]; then
        host_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 \
                    "http://${ct_ip}:${UI_PORT}/" || true)
        if [[ "$host_code" =~ ^[23][0-9][0-9]$ ]]; then
            ok "Vom Host erreichbar: http://${ct_ip}:${UI_PORT} (HTTP ${host_code})"
        else
            warn "Im CT OK, aber vom Proxmox-Host nicht erreichbar (HTTP ${host_code:-000} über http://${ct_ip}:${UI_PORT})."
            info "Prüfe CT-Firewall (pct config $ct_id | grep -E 'net0|firewall') und Bridge-Setup."
        fi
    else
        warn "Container-IP konnte nicht ermittelt werden."
    fi
}

# ── Zusammenfassung ────────────────────────────────────────────────────────
print_summary() {
    header "🐦  WhosAtMyFeeder ist bereit!"

    local ct_ip=""
    ct_ip=$(get_ct_ip "$CT_ID")
    if [[ -z "$ct_ip" ]]; then
        ct_ip="<IP-ADRESSE>"
    fi

    echo ""
    echo -e "  ${GREEN}${BOLD}════════════════════════════════════════════════════════════${NC}"
    echo -e "  ${GREEN}  🌐 Web-UI:    http://${ct_ip}:${UI_PORT}${NC}"
    echo -e "  ${GREEN}  ⚙️  Einstellungen: http://${ct_ip}:${UI_PORT}/settings${NC}"
    echo -e "  ${GREEN}  🖼️  Vogel-Galerie: http://${ct_ip}:${UI_PORT}/gallery${NC}"
    echo -e "  ${GREEN}  📊 Statistik:     http://${ct_ip}:${UI_PORT}/stats${NC}"
    echo -e "  ${GREEN}  🩺 Diagnose:      http://${ct_ip}:${UI_PORT}/diagnose${NC}"
    echo -e "  ${GREEN}  💾 Backup/Wartung: http://${ct_ip}:${UI_PORT}/backup${NC}"
    echo -e "  ${GREEN}  🗄️  Archiv · 🔔 Benachrichtigungen · HA: unter ⚙️ Einstellungen${NC}"
    echo -e "  ${GREEN}  🐚 Terminal:  pct enter ${CT_ID}${NC}"
    if [[ -n "$CT_PASSWORD" ]]; then
        echo -e "  ${GREEN}  🔑 Root-PW:   ${CT_PASSWORD}${NC}"
    fi
    echo -e "  ${GREEN}  🔧 Installer: v${INSTALLER_VERSION} (upstream ${UPSTREAM_OWNER}/${UPSTREAM_REPO}, Ref ${UPSTREAM_REF:0:12})${NC}"
    echo -e "  ${GREEN}  ⚙️  Config:    ${APP_DIR}/config/config.yml (im Container)${NC}"
    echo -e "  ${GREEN}  💾 Daten:     ${APP_DIR}/data/speciesid.db (SQLite, im Container)${NC}"
    echo -e "  ${GREEN}${BOLD}════════════════════════════════════════════════════════════${NC}"
    echo ""
    echo -e "  ${CYAN}Voraussetzungen in Frigate (bitte prüfen):${NC}"
    echo "  1. Kamera(s) tracken und snapshotten das Objekt 'bird'"
    echo "     (objects.track: [bird], snapshots.enabled: true)"
    echo "  2. Frigate nutzt den MQTT-Broker, der hier konfiguriert ist"
    echo "  3. Frigate-URL ist vom Container aus erreichbar (Port 5000)"
    echo ""
    echo -e "  ${CYAN}Konfiguration anpassen (Frigate-URL, MQTT, Kameras, Threshold):${NC}"
    echo "     http://${ct_ip}:${UI_PORT}/settings   (im Browser – mit Test-Button + Auto-Neustart)"
    echo "     pct enter ${CT_ID}   →   vi ${APP_DIR}/config/config.yml (Editor der Wahl)"
    echo "     pct exec ${CT_ID} -- docker compose --project-directory ${APP_DIR} restart"
    echo "     oder per Installer-Flags:"
    echo "       ${ONE_LINER} --update --frigate-url http://192.168.1.75:5000 \\"
    echo "         --mqtt-server 192.168.1.75 --cameras birdcam --threshold 0.7"
    echo ""
    echo -e "  ${CYAN}Nützliche Befehle (exakt kopierbar):${NC}"
    echo "  Status:    ${ONE_LINER} --status"
    echo "  Update:    ${ONE_LINER} --update"
    echo "  Deinstall: ${ONE_LINER} --uninstall"
    echo "  Logs:      pct exec ${CT_ID} -- docker compose --project-directory ${APP_DIR} logs -f"
    echo ""
    if [[ "$FRIGATE_URL" == "http://192.168.1.75:5000" || "$MQTT_SERVER" == "192.168.1.75" ]]; then
        warn "Achtung: In der Config stehen noch die Upstream-Beispielwerte"
        warn "(Frigate http://192.168.1.75:5000 / MQTT 192.168.1.75) – bitte anpassen!"
    fi
    warn "Daten (SQLite-DB + Config) liegen unter ${APP_DIR} im CT – ein --update erhält sie, pct destroy löscht sie."
    warn "Für Backups: pct backup / vzdump (oder regelmäßiger Snapshot)."
    if [[ "$CT_IP" == "dhcp" ]]; then
        warn "CT hat DHCP – empfohlen: DHCP-Reservierung im Router, damit die URL stabil bleibt."
    fi
}

# ── Install ────────────────────────────────────────────────────────────────
do_install() {
    header "🐦 Installiere WhosAtMyFeeder (LXC)"
    info "Installer-Version: v${INSTALLER_VERSION}"

    if [[ $EUID -ne 0 ]]; then
        die "Bitte als root ausführen (auf dem Proxmox-Host)."
    fi
    if ! command -v pct >/dev/null 2>&1; then
        die "pct nicht gefunden – das Script muss auf einem Proxmox-VE-Host laufen."
    fi

    detect_interactive

    local existing
    existing=$(find_ct_id_by_hostname || true)
    if [[ -n "$existing" ]]; then
        if $FORCE_RECREATE; then
            warn "Container $existing ($CT_HOSTNAME) existiert – --force: lösche und lege neu an."
            pct stop "$existing" || true
            pct destroy "$existing" --purge
        elif $INTERACTIVE && ask_yes_no "Container $existing ($CT_HOSTNAME) existiert bereits – Update durchführen?" j; then
            UPDATE=true
            do_update
            exit 0
        else
            die "Container $existing mit Hostname '$CT_HOSTNAME' existiert bereits.\n  Update:  ${ONE_LINER} --update\n  Neu aufsetzen:  ${ONE_LINER} --force"
        fi
    fi

    prompt_config
    prompt_ct_settings

    # Debian-Template sicherstellen (13 bevorzugt, Fallback 12), arch-bewusst.
    header "🧱 Container-Template"
    local arch template="" t_arch
    arch=$(host_arch)
    if [[ -z "$arch" ]]; then
        die "Host-Architektur $(uname -m) wird nicht unterstützt (amd64/arm64 erwartet)."
    fi
    info "Host-Architektur: $(uname -m) → Template-Suffix '${arch}'"

    template=$(pveam list local 2>/dev/null | awk '{print $1}' \
        | grep -o "debian-1[23]-standard[^ ]*_${arch}\\.tar[^ ]*" | sort -rV | head -1 || true)
    if [[ -z "$template" ]]; then
        info "Kein passendes Debian-12/13-Template (${arch}) vorhanden – lade es herunter ..."
        pveam update >/dev/null 2>&1 || true
        template=$(pveam available --section system 2>/dev/null \
            | grep -o "debian-1[23]-standard[^ ]*_${arch}\\.tar[^ ]*" | sort -rV | head -1 || true)
        if [[ -z "$template" ]]; then
            die "Kein debian-12/13-standard-Template für ${arch} gefunden (pveam available leer?)."
        fi
        pveam download local "$template" >/dev/null 2>&1 || true
    fi
    ok "Template: ${template} (arch ${arch})"

    t_arch="${template%.tar*}"
    t_arch="${t_arch##*_}"
    if [[ "$t_arch" != "$arch" ]]; then
        die "Template '${template}' passt nicht zur Host-Architektur ($(uname -m) → ${arch}).\n  Bitte ein ${arch}-Template bereitstellen: pveam available --section system | grep ${arch}"
    fi

    select_storage

    # ID, Passwort & Validierung
    if [[ -z "$CT_ID" ]]; then
        CT_ID=$(find_free_id)
        info "Nächste freie CT-ID: $CT_ID"
    fi
    if ! [[ "$CT_ID" =~ ^[0-9]+$ ]] || ((CT_ID < 100 || CT_ID > 999999999)); then
        die "Ungültige Container-ID: '$CT_ID' (100–999999999 erwartet)"
    fi
    if pct status "$CT_ID" &>/dev/null || { command -v qm >/dev/null 2>&1 && qm status "$CT_ID" &>/dev/null; }; then
        die "ID ${CT_ID} ist bereits belegt (CT oder VM)."
    fi
    if [[ -z "$CT_PASSWORD" ]]; then
        CT_PASSWORD=$(openssl rand -base64 12 2>/dev/null || true)
        if [[ -z "$CT_PASSWORD" ]]; then
            CT_PASSWORD="${APP_SLUG}-$(date +%s)"
        fi
    fi

    # Container anlegen
    header "🚀 Erzeuge Container $CT_ID ($CT_HOSTNAME)"
    local net0="name=eth0,bridge=${CT_BRIDGE},ip=${CT_IP}"
    if [[ -n "$CT_GATEWAY" ]]; then
        net0+=",gateway=${CT_GATEWAY}"
    fi
    net0+=",firewall=0"
    local ssh_keys_args=()
    if [[ -n "$CT_SSHKEY" ]]; then
        if [[ "$CT_SSHKEY" == http://* || "$CT_SSHKEY" == https://* ]]; then
            info "Lade SSH-Public-Key herunter ..."
            wget -q --tries=3 -O "$TMP_DIR/sshkey.pub" "$CT_SSHKEY" || die "SSH-Key-URL nicht ladbar: $CT_SSHKEY"
        elif [[ -f "$CT_SSHKEY" ]]; then
            cp "$CT_SSHKEY" "$TMP_DIR/sshkey.pub"
        else
            die "SSH-Key-Datei nicht gefunden: $CT_SSHKEY"
        fi
        if [[ ! -s "$TMP_DIR/sshkey.pub" ]]; then
            die "SSH-Key-Datei ist leer: $CT_SSHKEY"
        fi
        SSH_KEY_FILE="$TMP_DIR/sshkey.pub"
        ok "SSH-Public-Key wird in den Container installiert (ssh-key-Login als root)"
        ssh_keys_args=(--ssh-public-keys "$SSH_KEY_FILE")
    fi
    pct create "$CT_ID" "local:vztmpl/${template}" \
        --hostname "$CT_HOSTNAME" \
        --cores "$CT_CORES" \
        --memory "$CT_MEMORY" \
        --swap "$CT_SWAP" \
        --rootfs "${CT_STORAGE}:${CT_ROOTFS}" \
        --net0 "$net0" \
        --unprivileged "$UNPRIV" \
        --features nesting=1,keyctl=1 \
        --onboot 1 \
        --start 1 \
        --description "${APP_NAME} – https://github.com/${UPSTREAM_OWNER}/${UPSTREAM_REPO}" \
        --password "$CT_PASSWORD" \
        "${ssh_keys_args[@]}"
    verify_ct_started "$CT_ID"

    wait_for_ct_network "$CT_ID"
    verify_ct_dns "$CT_ID"

    WRITE_CONFIG=1
    WEBUI_PORT=7766
    run_inner_setup "$CT_ID"
    verify_installation "$CT_ID"
    print_summary
}

# ── Update ─────────────────────────────────────────────────────────────────
do_update() {
    header "🔄 Update WhosAtMyFeeder (Config + SQLite-DB bleiben erhalten)"

    local ct_id
    ct_id=$(find_ct_id_by_hostname || true)
    if [[ -z "$ct_id" ]]; then
        die "Kein Container mit Hostname '$CT_HOSTNAME' gefunden.\n  Erst installieren:  ${ONE_LINER}"
    fi
    CT_ID="$ct_id"

    ensure_ct_running "$ct_id"
    verify_ct_dns "$ct_id"

    # Bestehende Config aus dem CT lesen – für Merge/Port und Status
    local have_existing=false
    if load_existing_config "$ct_id"; then
        have_existing=true
        local v p cams
        if ! $FRIGATE_URL_SET; then
            v=$(existing_get frigate_url); [[ -n "$v" ]] && FRIGATE_URL=$(unquote_yaml "$v")
        fi
        if ! $MQTT_SERVER_SET; then
            v=$(existing_get mqtt_server); [[ -n "$v" ]] && MQTT_SERVER=$(unquote_yaml "$v")
        fi
        if ! $MQTT_AUTH_SET; then
            v=$(unquote_yaml "$(existing_get mqtt_auth)")
            case "${v,,}" in
                true|1|yes|ja|on) MQTT_AUTH=true ;;
                false|0|no|nein|off|"") MQTT_AUTH=false ;;
            esac
        fi
        if ! $MQTT_USER_SET; then
            v=$(existing_get mqtt_username); [[ -n "$v" ]] && MQTT_USER=$(unquote_yaml "$v")
        fi
        if ! $MQTT_PASSWORD_SET; then
            v=$(existing_get mqtt_password); [[ -n "$v" ]] && MQTT_PASSWORD=$(unquote_yaml "$v")
        fi
        if ! $CAMERAS_SET; then
            cams=$(existing_cameras)
            if [[ -n "$cams" ]]; then
                cams=$(printf '%s' "$cams" | sed "s/'//g; s/\"//g")
                [[ -n "$cams" ]] && CAMERAS="$cams"
            fi
        fi
        if ! $OBJECT_SET; then
            v=$(existing_get object); [[ -n "$v" ]] && OBJECT=$(unquote_yaml "$v")
        fi
        if ! $THRESHOLD_SET; then
            v=$(existing_get threshold); [[ -n "$v" ]] && THRESHOLD=$(unquote_yaml "$v")
        fi
        p=$(existing_get port)
        if [[ "$p" =~ ^[0-9]+$ ]] && ((p >= 1 && p <= 65535)); then
            WEBUI_PORT="$p"
        else
            WEBUI_PORT=7766
        fi
    else
        WEBUI_PORT=7766
    fi

    WRITE_CONFIG=0
    if $FRIGATE_URL_SET || $MQTT_SERVER_SET || $MQTT_AUTH_SET \
        || $MQTT_USER_SET || $MQTT_PASSWORD_SET || $CAMERAS_SET \
        || $OBJECT_SET || $THRESHOLD_SET; then
        WRITE_CONFIG=1
        WEBUI_PORT=7766
    fi
    # Auch bei gemergten Werten validieren (Config kann von Hand editiert sein)
    validate_config

    run_inner_setup "$ct_id"
    verify_installation "$ct_id"

    ok "Update abgeschlossen – Config und Daten (SQLite-DB) blieben erhalten."
    if $have_existing; then
        info "Bestehende Config wurde übernommen (${APP_DIR}/config/config.yml)."
    fi
    print_summary
}

# ── Uninstall ──────────────────────────────────────────────────────────────
do_uninstall() {
    header "🗑️  Deinstalliere WhosAtMyFeeder"

    local ct_id
    ct_id=$(find_ct_id_by_hostname || true)
    if [[ -z "$ct_id" ]]; then
        warn "Kein Container mit Hostname '$CT_HOSTNAME' gefunden – nichts zu tun."
        return 0
    fi
    CT_ID="$ct_id"

    warn "Container $ct_id ($CT_HOSTNAME) wird GESTOPPT und GELÖSCHT."
    warn "ALLE Daten gehen verloren: SQLite-DB mit allen Vogel-Erkennungen, Config, Build-Image."
    if ! $ASSUME_YES; then
        local answer=""
        if ! read -r -t 60 -p "Wirklich löschen? (ja/NEIN): " answer; then
            die "Keine Bestätigung erhalten (nicht-interaktiv?) – nichts gelöscht.\n  Erzwingen:  ${ONE_LINER} --uninstall --yes"
        fi
        if [[ "$answer" != "ja" ]]; then
            info "Abgebrochen – nichts gelöscht."
            return 0
        fi
    fi
    pct stop "$ct_id" || true
    pct destroy "$ct_id" --purge
    ok "Container $ct_id entfernt."
}

# ── Status ─────────────────────────────────────────────────────────────────
do_status() {
    header "📊 Status WhosAtMyFeeder"
    info "Installer-Version: v${INSTALLER_VERSION} | Upstream-Pin: ${UPSTREAM_REF:0:12}"

    local ct_id
    ct_id=$(find_ct_id_by_hostname || true)
    if [[ -z "$ct_id" ]]; then
        warn "Kein Container mit Hostname '$CT_HOSTNAME' gefunden."
        info "Installieren:  ${ONE_LINER}"
        return 0
    fi
    CT_ID="$ct_id"

    pct list 2>/dev/null | awk -v id="$ct_id" '$1==id {print "Container:  " $1 " (" $2 ") – " $NF}'

    local state
    state=$(pct status "$ct_id" 2>/dev/null | awk '{print $2}' || true)
    if [[ "$state" != "running" ]]; then
        warn "Container $ct_id ist nicht gestartet (${state:-unbekannt}) – Service/Stack/Web-UI ohne Start nicht prüfbar."
        info "Starten:    pct start $ct_id"
        return 0
    fi

    if pct exec "$ct_id" -- systemctl is-active --quiet whosatmyfeeder 2>/dev/null; then
        ok "Service:   whosatmyfeeder läuft (systemctl is-active)"
    else
        err "Service:   whosatmyfeeder läuft NICHT"
        info "Logs:      pct exec $ct_id -- journalctl -u whosatmyfeeder -e"
    fi

    local ps_out=""
    ps_out=$(pct exec "$ct_id" -- docker compose --project-directory "$APP_DIR" ps --format '{{.Service}} {{.State}}' 2>/dev/null || true)
    if [[ -n "$ps_out" ]]; then
        info "Stack:     $(echo "$ps_out" | tr '\n' ' ' | sed 's/ $//')"
    else
        warn "Stack:     docker compose ps lieferte nichts (Stack noch nie gestartet?)"
    fi

    if load_existing_config "$ct_id"; then
        local f_url m_srv m_auth m_user cams thresh wport
        f_url=$(unquote_yaml "$(existing_get frigate_url)")
        m_srv=$(unquote_yaml "$(existing_get mqtt_server)")
        m_auth=$(unquote_yaml "$(existing_get mqtt_auth)")
        m_user=$(unquote_yaml "$(existing_get mqtt_username)")
        cams=$(existing_cameras | sed "s/'//g; s/\"//g")
        thresh=$(unquote_yaml "$(existing_get threshold)")
        wport=$(unquote_yaml "$(existing_get port)")
        info "Frigate:   ${f_url:-<leer>}"
        if [[ "${m_auth,,}" == "true" || "$m_auth" == "1" || "${m_auth,,}" == "yes" || "${m_auth,,}" == "ja" ]]; then
            info "MQTT:      ${m_srv:-<leer>} (Auth an, User: ${m_user:-<leer>}, Passwort gesetzt)"
        else
            info "MQTT:      ${m_srv:-<leer>} (ohne Auth)"
        fi
        info "Kameras:   ${cams:-<leer>} | Objekt: $(unquote_yaml "$(existing_get object)") | Threshold: ${thresh:-<leer>}"
        info "Web-Port:  ${UI_PORT} (Host) → ${wport:-7766} (Container)"
    else
        warn "Config:    ${APP_DIR}/config/config.yml nicht gefunden/lesbar"
    fi

    local img_tag=""
    img_tag=$(pct exec "$ct_id" -- sed -n 's/.*image: whosatmyfeeder://p' "$APP_DIR/docker-compose.yaml" 2>/dev/null | head -1 || true)
    if [[ -n "$img_tag" ]]; then
        info "Image:     whosatmyfeeder:${img_tag}"
    fi

    local mqtt_ok=false
    if pct exec "$ct_id" -- docker compose --project-directory "$APP_DIR" logs --tail 200 whosatmyfeeder 2>/dev/null \
        | grep -q "MQTT Connected"; then
        mqtt_ok=true
    fi
    if $mqtt_ok; then
        ok "MQTT:      verbunden (Frigate-Events werden verarbeitet)"
    else
        warn "MQTT:      (noch) nicht verbunden – Logs: pct exec $ct_id -- docker compose --project-directory $APP_DIR logs --tail 50"
    fi

    local ip code=""
    ip=$(get_ct_ip "$ct_id")
    if [[ -n "$ip" ]]; then
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://${ip}:${UI_PORT}/" || true)
        if [[ "$code" =~ ^[23][0-9][0-9]$ ]]; then
            ok "Web-UI:    http://${ip}:${UI_PORT}  (HTTP ${code})"
        else
            warn "Web-UI:    HTTP-Code ${code:-unbekannt} von http://${ip}:${UI_PORT}"
        fi
    else
        warn "Container hat keine IP (läuft er?)."
    fi
}

# ── Main ───────────────────────────────────────────────────────────────────
parse_args "$@"

TMP_DIR=$(mktemp -d)

if $UNINSTALL; then
    do_uninstall
elif $UPDATE; then
    do_update
elif $STATUS_CHECK; then
    do_status
else
    do_install
fi
