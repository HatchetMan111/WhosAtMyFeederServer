#!/usr/bin/env bash
# =============================================================================
#  🧪 WhosAtMyFeeder-Proxmox – Mock-Harness
#  Testet install/whosatmyfeeder.sh End-to-End gegen gemockte Proxmox-/Docker-
#  Umgebung:
#   - `unshare -rm` mappt den Harness-User auf root (EUID-Prüfung des Scripts)
#   - pct/pveam/pvesm/qm/curl/apt/git/docker/systemctl/ip/hostname/getent als
#     Mocks (Fakebin)
#   - Inner-Script läuft ECHT (nur Pfade auf Mock-Root umgeschrieben, Docker,
#     git, systemctl & apt gemockt) – inkl. Bootstrap-Reihenfolge (nacktes
#     Debian: kein curl/git/docker → apt "installiert" curl+git, get.docker.com
#     "installiert" docker)
#  Usage: bash harness/run.sh [-v]   (Exit 0 = alle Cases grün)
# =============================================================================
set -u
SCRIPT="/home/phil/Proxmox-Scripts/WhosAtMyFeeder-Proxmox/install/whosatmyfeeder.sh"
[[ -f "$SCRIPT" ]] || { echo "✘ Installer nicht gefunden: $SCRIPT"; exit 1; }

MK=$(mktemp -d /tmp/wamf-harness.XXXXXX)
KEEP="${HARNESS_KEEP:-0}"
trap 'if [[ "$KEEP" == "1" ]]; then echo "(Behalten: $MK)"; else rm -rf "$MK"; fi' EXIT
HS="$MK/state"                       # Mock-Status (ct_list, Calls, Hebel)
HOSTBIN="$MK/bin-host"               # Mocks für das HOST-Script
INNERBIN="$MK/bin-inner"             # Mocks für pct-exec (im CT)
CASES="$MK/cases"; mkdir -p "$HS" "$HOSTBIN" "$INNERBIN" "$CASES" \
    "$MK/etc/systemd/system" "$MK/etc/ssl/certs" "$MK/etc/dhcp" \
    "$MK/opt" "$MK/root" "$MK/var/log" "$MK/tmp"
CT_IP="10.120.5.42"
VER="787c665"                        # Upstream-Commit-Short (wie im Installer gepinnt)

echo "$CT_IP" > "$HS/ct_ip"
echo "x86_64" > "$HS/uname_m"
: > "$HS/ct_list"                    # Zeilen: "VMID Status Hostname"
: > "$HS/qm_list"                    # Zeilen wie `qm list` (VMID …)
echo "getent_mode=ok" > "$HS/getent_mode"
echo "$VER" > "$HS/rev_short"
touch "$MK/etc/ssl/certs/ca-certificates.crt"

PASSED=0; FAILED=0; CUR_NAME=""; CUR_DIR=""

pass() { PASSED=$((PASSED+1)); echo "  ✔ $CUR_NAME – $1"; }
fail() { FAILED=$((FAILED+1)); echo "  ✘ $CUR_NAME – $1"; [[ -n "${2:-}" ]] && echo "      ↳ $2"; }

t()    { CUR_NAME="$1"; CUR_DIR=$(mktemp -d "$CASES/case.XXXXXX"); }
assert_exit() {
    local want="$1" got="$2"
    if [[ "$got" == "$want" ]]; then pass "exit=$got (erwartet $want)"
    else fail "exit=$got, erwartet $want"; fi
}
assert_out() {
    if /bin/grep -qF -- "$1" "$CUR_DIR/out.log" 2>/dev/null; then pass "Ausgabe enthält: $1"
    else fail "Ausgabe enthält NICHT: $1"; fi
}
assert_no_out() {
    if /bin/grep -qF -- "$1" "$CUR_DIR/out.log" 2>/dev/null; then fail "Ausgabe enthält (sollte nicht): $1"
    else pass "Ausgabe enthält nicht (korrekt): $1"; fi
}
assert_file() {
    if [[ -f "$1" ]]; then pass "Datei: $1"
    else fail "Datei fehlt: $1"; fi
}
# shellcheck disable=SC2329  # Debug-Helfer, absichtlich in Reserve
assert_no_file() {
    if [[ -f "$1" ]]; then fail "Datei existiert (sollte nicht): $1"
    else pass "Datei fehlt (korrekt): $1"; fi
}
assert_fcontains() {
    if [[ -f "$1" ]] && /bin/grep -qF -- "$2" "$1"; then pass "$1 enthält: $2"
    else fail "$1 enthält NICHT: $2"; fi
}
assert_fregex() {
    if [[ -f "$1" ]] && /bin/grep -qE -- "$2" "$1"; then pass "$1 matcht: $2"
    else fail "$1 matcht NICHT: $2"; fi
}
assert_no_fcontains() {
    if [[ -f "$1" ]] && /bin/grep -qF -- "$2" "$1"; then fail "$1 enthält (sollte nicht): $2"
    else pass "$1 enthält nicht (korrekt): $2"; fi
}
assert_calls() { # COUNT needle in calls.log (Host-Mocks: pct/systemctl/apt/getent/git)
    local want="$1" needle="$2" got
    got=$(/bin/grep -cF -- "$needle" "$HS/calls.log" 2>/dev/null || true)
    if [[ "$got" -ge "$want" ]]; then pass "Calls ≥$want: $needle (ist $got)"
    else fail "Calls <$want: $needle (ist $got)"; fi
}
assert_docker() { # COUNT needle in docker_calls.log
    local want="$1" needle="$2" got
    got=$(/bin/grep -cF -- "$needle" "$HS/docker_calls.log" 2>/dev/null || true)
    if [[ "$got" -ge "$want" ]]; then pass "Docker-Calls ≥$want: $needle (ist $got)"
    else fail "Docker-Calls <$want: $needle (ist $got)"; fi
}
# shellcheck disable=SC2329  # Debug-Helfer, absichtlich in Reserve
dump_case() {
    echo "---- out.log ($CUR_NAME) ----"; tail -n 50 "$CUR_DIR/out.log" 2>/dev/null
    echo "---- calls.log ----"; tail -n 25 "$HS/calls.log" 2>/dev/null
}

# ── Mock-Umgebung bauen (env -i: Profil-Funktionen wie grep→ugrep meiden) ──
realbin() { env -i /bin/sh -c "command -v $1" || { echo "✘ real binary fehlt: $1"; exit 1; }; }
REAL_SLEEP=$(realbin sleep)
link_real() { # echte Binaries per Symlink verfügbar halten (Shadowing via PATH-Reihenfolge)
    local dest="$1"; shift
    local b
    for b in "$@"; do ln -sf "$(realbin "$b")" "$dest/$b"; done
}
link_real "$HOSTBIN" bash sh env awk sed grep cut head tail tr od mktemp tee openssl \
    seq cat mv cp rm mkdir chmod dirname basename sort uniq readlink date printf ls touch \
    stat id uname hostname wc sleep
ln -sf "$MK/mock-uname" "$HOSTBIN/uname"
ln -sf "$MK/mock-curl"  "$HOSTBIN/curl"
ln -sf "$MK/mock-pct"   "$HOSTBIN/pct"
ln -sf "$MK/mock-pveam" "$HOSTBIN/pveam"
ln -sf "$MK/mock-pvesm" "$HOSTBIN/pvesm"
ln -sf "$MK/mock-qm"    "$HOSTBIN/qm"
ln -sf "$MK/mock-sleep" "$HOSTBIN/sleep"
ln -sf "$MK/mock-sleep" "$INNERBIN/sleep"

# ── Inner-Fakebin: nacktes Debian simulieren (KEIN curl, KEIN git, KEIN docker) ──
# PATH im Inner ist AUSSCHLIESSLICH $INNERBIN (kein /usr/bin!) – sonst würde
# ein echtes curl/git/docker des Desktops das Bootstrap-Design aushebeln.
link_real "$INNERBIN" bash sh env awk sed grep cut head tail tr od seq cat mv cp rm \
    mkdir chmod dirname basename sort uniq printf ls touch readlink stat uname \
    tee openssl wc ln base64
ln -sf "$MK/mock-aptget"    "$INNERBIN/apt-get"
ln -sf "$MK/mock-systemctl" "$INNERBIN/systemctl"
ln -sf "$MK/mock-ip"        "$INNERBIN/ip"
ln -sf "$MK/mock-hostname"  "$INNERBIN/hostname"
ln -sf "$MK/mock-getent"    "$INNERBIN/getent"

seed_inner_tools() { # simuliert bereits installiertes curl+git+docker (Update-Pfad)
    ln -sf "$MK/mock-curl"   "$INNERBIN/curl"
    ln -sf "$MK/mock-git"    "$INNERBIN/git"
    ln -sf "$MK/mock-docker" "$INNERBIN/docker"
}
unseed_inner_tools() {
    rm -f "$INNERBIN/curl" "$INNERBIN/git" "$INNERBIN/docker"
}

# ══════════════════════════ Mock-Binaries ══════════════════════════════════
cat > "$MK/mock-sleep" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF

cat > "$MK/mock-uname" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?HARNESS_STATE fehlt}"
if [[ "${1:-}" == "-m" && -f "$HS/uname_m" ]]; then
    cat "$HS/uname_m"
    exit 0
fi
exec /bin/uname "$@"
EOF

cat > "$MK/mock-pct" <<'EOF'
#!/usr/bin/env bash
# pct-Mock: State in $HARNESS_STATE, Mock-Root = dirname davon
set -u
HS="${HARNESS_STATE:?HARNESS_STATE fehlt}"
MK="$(dirname "$HS")"
echo "pct $*" >> "$HS/calls.log"
cmd="${1:-}"; id="${2:-}"
if [[ $# -gt 0 ]]; then shift; fi
if [[ $# -gt 0 ]]; then shift; fi

case "$cmd" in
    list)
        printf 'VMID       Status     Lock Name\n'
        [[ -s "$HS/ct_list" ]] && cat "$HS/ct_list"
        exit 0 ;;
    status)
        f="$HS/ct_${id}.status"
        [[ -f "$f" ]] || exit 2
        echo "status: $(cat "$f")"; exit 0 ;;
    create)
        echo "pct $cmd $id $*" >> "$HS/calls.log"
        if [[ -f "$HS/create_fail" ]]; then echo "mock: create fehlgeschlagen" >&2; exit 255; fi
        tmpl="$1"; shift
        tmpl_base="${tmpl##*/}"
        if [[ ! -f "$HS/templates/$tmpl_base" ]]; then
            echo "mock: Template $tmpl nicht vorhanden" >&2; exit 2
        fi
        { echo "TEMPLATE=$tmpl"; echo "ARGS=$*"; } > "$HS/ct_${id}.create"
        hostname="ct-$id"
        prev=""
        for a in "$@"; do
            if [[ "$prev" == "--hostname" ]]; then hostname="$a"; fi
            prev="$a"
        done
        echo "$id running $hostname" >> "$HS/ct_list"
        echo "running" > "$HS/ct_${id}.status"
        echo "$hostname" > "$HS/ct_${id}.hostname"
        # spawn_fail: pct create --start meldet gescheiterten Spawn nicht über Exit
        if [[ -f "$HS/spawn_fail" ]]; then
            echo "sync_wait: 34 An error occurred in another process (expected sequence number 7)" >&2
            echo "__lxc_start: 2127 Failed to spawn container \"$id\"" >&2
            /bin/sed -i "s|^$id .*|$id stopped $hostname|" "$HS/ct_list"
            echo "stopped" > "$HS/ct_${id}.status"
            exit 0
        fi
        exit 0 ;;
    start)
        [[ -f "$HS/ct_${id}.status" ]] || { echo "mock: CT $id unbekannt" >&2; exit 2; }
        if [[ -f "$HS/spawn_fail" ]]; then
            echo "__lxc_start: 2127 Failed to spawn container \"$id\"" >&2
            exit 1
        fi
        echo "running" > "$HS/ct_${id}.status"
        /bin/sed -i "s|^$id .*|$id running $(cat "$HS/ct_${id}.hostname" 2>/dev/null || echo ct-$id)|" "$HS/ct_list"
        exit 0 ;;
    stop)
        [[ -f "$HS/ct_${id}.status" ]] || { echo "mock: CT $id unbekannt" >&2; exit 2; }
        echo "stopped" > "$HS/ct_${id}.status"
        /bin/sed -i "s|^$id .*|$id stopped $(cat "$HS/ct_${id}.hostname" 2>/dev/null || echo ct-$id)|" "$HS/ct_list"
        exit 0 ;;
    destroy)
        /bin/sed -i "/^$id /d" "$HS/ct_list"
        rm -f "$HS/ct_${id}".status "$HS/ct_${id}".create "$HS/ct_${id}.hostname"
        exit 0 ;;
    push)
        src="$1"; dst="$2"; shift 2
        mkdir -p "$MK$(dirname "$dst")"
        # Inner-Script: /etc/ und /tmp/-Pfade auf Mock-Root umschreiben.
        # Reihenfolge WICHTIG: /tmp zuerst – die /etc-Ersetzung injiziert selbst
        # ein /tmp/ (Mock-Root liegt unter /tmp) und würde doppelt umgeschrieben.
        /bin/sed -e "s|/tmp/|$MK/tmp/|g" -e "s|/etc/|$MK/etc/|g" "$src" > "$MK$dst"
        exit 0 ;;
    exec)
        # pct exec ID -- env K=V... cmd...   (gestoppter CT → Exit 255)
        [[ "${1:-}" == "--" ]] && shift
        envs=()
        if [[ "${1:-}" == "env" ]]; then
            shift
            while [[ "${1:-}" == *=* && "${1:-}" != -* ]]; do envs+=("$1"); shift; done
        fi
        if [[ ! -f "$HS/ct_${id}.status" || "$(cat "$HS/ct_${id}.status" 2>/dev/null)" != "running" ]]; then
            echo "mock: CT $id läuft nicht" >&2
            echo "pct exec $id (ABGELEHNT – CT gestoppt)" >> "$HS/calls.log"
            exit 255
        fi
        if [[ -f "$HS/exec_fail" ]]; then
            echo "mock: exec erzwingt Fehler" >&2
            exit 255
        fi
        INNERBIN="$MK/bin-inner"
        rewrite_path() {
            local a="$1"
            a="${a//\/opt\/whosatmyfeeder/$MK/opt/whosatmyfeeder}"
            a="${a//\/root\//$MK/root/}"
            a="${a//\/var\/log/$MK/var/log}"
            a="${a//\/etc\//$MK/etc/}"
            printf '%s' "$a"
        }
        newargs=()
        for a in "$@"; do
            newargs+=("$(rewrite_path "$a")")
        done
        newenvs=()
        for a in ${envs[@]+"${envs[@]}"}; do
            newenvs+=("$(rewrite_path "$a")")
        done
        exec env -i PATH="$INNERBIN" \
            HARNESS_STATE="$HS" MKROOT="$MK" \
            HOME=/root TERM=dumb LANG=C.UTF-8 \
            ${newenvs[@]+"${newenvs[@]}"} \
            "${newargs[@]}"
        ;;
    enter|config|rollback|clone|resume|suspend|reboot|snapshot|delvolume|mount|resize|move|reindex|set)
        exit 0 ;;
    *)
        echo "mock-pct: unbekannter Befehl $cmd" >&2; exit 1 ;;
esac
EOF

cat > "$MK/mock-qm" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
echo "qm $*" >> "$HS/calls.log"
sub="${1:-}"
case "$sub" in
    list)
        printf '      VMID NAME                 STATUS     MEM(MB)    BOOTDISK(GB) PID\n'
        [[ -s "$HS/qm_list" ]] && cat "$HS/qm_list"
        exit 0 ;;
    status)
        id="${2:-}"
        if [[ -s "$HS/qm_list" ]] && awk -v id="$id" '$1==id {found=1} END {exit !found}' "$HS/qm_list"; then
            echo "status: running"
            exit 0
        fi
        exit 2 ;;
    *) exit 0 ;;
esac
EOF

cat > "$MK/mock-pveam" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
echo "pveam $*" >> "$HS/calls.log"
TMPL="local:vztmpl/debian-13-standard_13.2-1_amd64.tar.zst"
TMPL_ARM="local:vztmpl/debian-13-standard_13.6-1_arm64.tar.zst"
case "${1:-}" in
    list)
        if [[ -f "$HS/template_downloaded" && ! -f "$HS/pveam_empty" ]]; then
            echo "$TMPL  123456789"
            [[ -f "$HS/pveam_both_arch" ]] && echo "$TMPL_ARM  123456789"
        fi
        exit 0 ;;
    available)
        if [[ ! -f "$HS/pveam_empty" ]]; then
            echo "system          $TMPL  123456789"
            [[ -f "$HS/pveam_both_arch" ]] && echo "system          $TMPL_ARM  123456789"
        fi
        exit 0 ;;
    update)   exit 0 ;;
    download)
        mkdir -p "$HS/templates"
        touch "$HS/templates/debian-13-standard_13.2-1_amd64.tar.zst"
        touch "$HS/templates/debian-13-standard_13.6-1_arm64.tar.zst"
        touch "$HS/template_downloaded"
        exit 0 ;;
esac
exit 0
EOF

cat > "$MK/mock-pvesm" <<'EOF'
#!/usr/bin/env bash
# pvesm-Mock: pvesm status --content rootdir liefert local (dir) + local-lvm (lvmthin)
set -u
HS="${HARNESS_STATE:?}"
echo "pvesm $*" >> "$HS/calls.log"
if [[ "${1:-}" == "status" ]]; then
    printf 'Name             Type     Status           Total            Used       Available        %%\n'
    if [[ ! -f "$HS/no_thin" ]]; then
        printf 'local-lvm        lvmthin  active       1073741824       134217728       939524096    12.50%%\n'
    fi
    printf 'local            dir      active        134217728        33554432       100663296    25.00%%\n'
    exit 0
fi
exit 0
EOF

cat > "$MK/mock-curl" <<'EOF'
#!/usr/bin/env bash
# curl-Mock: Health-/HTTP-Checks → 200/302/000; Downloads → Stub-Dateien
set -u
HS="${HARNESS_STATE:?}"
MK="$(dirname "$HS")"
url=""; outfile=""
prev=""
for a in "$@"; do
    if [[ "$prev" == "-o" ]]; then outfile="$a"; fi
    case "$a" in http://*|https://*) url="$a" ;; esac
    prev="$a"
done
echo "curl $*" >> "$HS/calls.log" 2>/dev/null || true

case "$url" in
    https://get.docker.com)
        # get.docker.com-Stub: "installiert" docker + compose-plugin (Mock)
        [[ -n "$outfile" ]] || { echo "curl mock: get.docker.com ohne -o" >&2; exit 1; }
        cat > "$outfile" <<'STUB'
#!/usr/bin/env bash
# get.docker.com-Mock-Stub: installiert docker-CLI + compose-plugin
INNERBIN_DIR="${MKROOT:?MKROOT fehlt}/bin-inner"
ln -sf "$MKROOT/mock-docker" "$INNERBIN_DIR/docker" 2>/dev/null
exit 0
STUB
        chmod +x "$outfile"
        exit 0 ;;
    https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/ui/*)
        [[ -f "$HS/ui_fetch_fail" ]] && { echo "curl mock: UI-Download fehlgeschlagen" >&2; exit 22; }
        rel="${url#https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/ui/}"
        case "$rel" in *..*|/*) echo "curl mock: unsicherer UI-Pfad $rel" >&2; exit 1 ;; esac
        [[ -n "$outfile" ]] || { echo "curl mock: $rel ohne -o" >&2; exit 1; }
        cp "/home/phil/Proxmox-Scripts/WhosAtMyFeeder-Proxmox/ui/$rel" "$outfile" \
            || { echo "curl mock: UI-Datei fehlt: $rel" >&2; exit 1; }
        exit 0 ;;
esac

# Health-/HTTP-Checks (Web-UI; 2xx/3xx zählen beide als "antwortet")
code="200"
if [[ -n "${MKROOT:-}" ]]; then
    # Inner-Ebene (Setup-Health-Checks + Verifikation über pct exec)
    [[ -f "$HS/fail_web" ]] && code="000"
    [[ -f "$HS/web_302"  ]] && code="302"
else
    # Host-Ebene (Erreichbarkeits-Check vom Proxmox-Host aus)
    [[ -f "$HS/host_curl_fail" ]] && code="000"
fi
echo "$code"
[[ "$code" == "000" ]] && exit 7 || exit 0
EOF

cat > "$MK/mock-git" <<'EOF'
#!/usr/bin/env bash
# git-Mock: klont/aktualisiert eine Fake-Quelle mit allen Pflichtdateien
set -u
HS="${HARNESS_STATE:?}"
echo "git $*" >> "$HS/calls.log"
GITDIR=""
# optionales globales -C DIR
if [[ "${1:-}" == "-C" ]]; then GITDIR="${2:-}"; shift 2; fi
populate_src() {
    local dir="$1"
    mkdir -p "$dir/.git" "$dir/config" "$dir/templates" "$dir/static/css" "$dir/static/images"
    cat > "$dir/Dockerfile" <<'DF'
FROM python:3.8
RUN apt-get update && apt-get install ffmpeg libsm6 libxext6  -y
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY model.tflite .
COPY birdnames.db .
COPY speciesid.py .
COPY webui.py .
COPY queries.py .
COPY templates/ ./templates/
COPY static/ ./static/

CMD python ./speciesid.py
DF
    printf 'Flask==2.3.2\n' > "$dir/requirements.txt"
    cat > "$dir/speciesid.py" <<'PYSRC'
# mock speciesid
from queries import get_common_name


def load_config():
    pass


def main():
    load_config()


if __name__ == '__main__':
    main()
PYSRC
    printf 'from flask import Flask\n\napp = Flask(__name__)\n\n@app.route("/")\ndef index():\n    return "ok"\n' > "$dir/webui.py"
    cat > "$dir/queries.py" <<'PYSRC'
# mock queries
import sqlite3


def get_common_name(scientific_name):
    result = None
    if result:
        return result[0]
    else:
        return "No common name found."
PYSRC
    printf 'mock model\n' > "$dir/model.tflite"
    printf 'mock birdnames\n' > "$dir/birdnames.db"
    printf 'frigate:\n  frigate_url: http://192.168.1.75:5000\n' > "$dir/config/config.yml"
    printf '<ul class="navbar-nav me-auto mb-2 mb-lg-0">\n\n</ul>\n' > "$dir/templates/base.html"
    touch "$dir/static/css/styles.css" "$dir/static/images/1x1.png"
}
cmd="${1:-}"; shift || true
case "$cmd" in
    clone)
        [[ -f "$HS/git_clone_fail" ]] && { echo "mock-git: clone fehlgeschlagen" >&2; exit 128; }
        url="${1:-}"; dir="${2:-}"
        populate_src "$dir"
        echo "$url" > "$HS/git_clone_url"
        exit 0 ;;
    fetch)
        [[ -f "$HS/git_fetch_fail" ]] && { echo "mock-git: fetch fehlgeschlagen" >&2; exit 128; }
        exit 0 ;;
    checkout)
        # checkout -f REF | checkout -f FETCH_HEAD
        [[ -f "$HS/git_checkout_fail" ]] && { echo "mock-git: checkout fehlgeschlagen" >&2; exit 1; }
        if [[ -n "$GITDIR" && ! -f "$GITDIR/Dockerfile" ]]; then
            populate_src "$GITDIR"
        fi
        exit 0 ;;
    reset|clean|remote)
        exit 0 ;;
    rev-parse)
        cat "$HS/rev_short" 2>/dev/null || echo "787c665"
        exit 0 ;;
    *)
        exit 0 ;;
esac
EOF

cat > "$MK/mock-docker" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
echo "docker $*" >> "$HS/docker_calls.log"
sub="${1:-}"
case "$sub" in
    --version|-v) echo "Docker version 27.5.1, build mock"; exit 0 ;;
    info) exit 0 ;;
    compose)
        shift  # "compose"
        # globale Flags mit Werten überspringen (--project-directory DIR, --file F)
        while [[ "${1:-}" == --* ]]; do
            case "$1" in
                --project-directory|--file|-f) shift 2 ;;
                *) shift ;;
            esac
        done
        c="${1:-}"
        case "$c" in
            version) echo "Docker Compose version v2.39.2"; exit 0 ;;
            config)
                [[ -f "$HS/docker_config_fail" ]] && exit 1
                exit 0 ;;
            build)
                [[ -f "$HS/build_fail" ]] && exit 1
                touch "$HS/build_done"; exit 0 ;;
            up)     touch "$HS/stack_up"; exit 0 ;;
            down|stop) rm -f "$HS/stack_up"; exit 0 ;;
            ps)
                [[ -f "$HS/ps_empty" ]] && exit 0
                if [[ -f "$HS/stack_up" && ! -f "$HS/service_down" ]]; then
                    printf 'whosatmyfeeder running\n'
                fi
                exit 0 ;;
            logs)
                if [[ -f "$HS/mqtt_ok" ]]; then
                    echo "MQTT Connected"
                else
                    echo "mock: MQTT connection refused (no broker in harness)"
                fi
                exit 0 ;;
            *)      exit 0 ;;
        esac ;;
    *) echo "mock-docker: $sub (ignored)"; exit 0 ;;
esac
EOF

cat > "$MK/mock-systemctl" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
MK="$(dirname "$HS")"
echo "systemctl $*" >> "$HS/calls.log"
MKDIR_MOCK="$MK"
unitdir="$MKDIR_MOCK/etc/systemd/system"
sub="${1:-}"
case "$sub" in
    daemon-reload) exit 0 ;;
    enable)
        mkdir -p "$unitdir"; echo "${2:-}" >> "$HS/enabled_units"; exit 0 ;;
    start)
        if [[ "${2:-}" == "whosatmyfeeder" ]]; then
            [[ -f "$unitdir/whosatmyfeeder.service" ]] || { echo "mock: whosatmyfeeder.service fehlt" >&2; exit 1; }
            touch "$HS/ws_active"
        elif [[ "${2:-}" == "docker" ]]; then
            touch "$HS/docker_active"
        fi
        exit 0 ;;
    stop)
        if [[ "${2:-}" == "whosatmyfeeder" ]]; then
            rm -f "$HS/ws_active"
        elif [[ "${2:-}" == "docker" ]]; then
            rm -f "$HS/docker_active"
        fi
        exit 0 ;;
    is-active)
        svc="${3:-${2:-}}"
        if [[ "$svc" == "whosatmyfeeder" && -f "$HS/ws_active" ]]; then exit 0; fi
        if [[ "$svc" == "docker" && -f "$HS/docker_active" ]]; then exit 0; fi
        exit 3 ;;
    status) echo "mock: ${2:-} active-ish"; exit 0 ;;
    *) exit 0 ;;
esac
EOF

cat > "$MK/mock-ip" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
if [[ -f "$HS/no_ip" ]]; then exit 0; fi
IP=$(cat "$HS/ct_ip" 2>/dev/null || echo "10.120.5.42")
printf '2: eth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq state UP group default qlen 1000\n'
printf '    inet %s/24 scope global eth0\n       valid_lft forever preferred_lft forever\n' "$IP"
exit 0
EOF

cat > "$MK/mock-hostname" <<'EOF'
#!/usr/bin/env bash
set -u
HS="${HARNESS_STATE:?}"
if [[ -f "$HS/no_ip" ]]; then exit 0; fi
IP=$(cat "$HS/ct_ip" 2>/dev/null || echo "10.120.5.42")
if [[ "${1:-}" == "-I" ]]; then printf '%s 2601:db8::1 \n' "$IP"; exit 0; fi
echo "whosatmyfeeder"; exit 0
EOF

cat > "$MK/mock-getent" <<'EOF'
#!/usr/bin/env bash
# DNS-Mock: ok | fail | flaky | fail_then_ok
set -u
HS="${HARNESS_STATE:?}"
mode="ok"
[[ -f "$HS/getent_mode" ]] && mode=$(/bin/sed -n 's/^getent_mode=//p' "$HS/getent_mode")
case "$mode" in
    ok) exit 0 ;;
    fail) exit 2 ;;
    flaky)
        n=$(cat "$HS/getent_count" 2>/dev/null || echo 0)
        n=$((n+1)); echo "$n" > "$HS/getent_count"
        if [[ $((n % 4)) -eq 0 ]]; then exit 2; fi
        exit 0 ;;
    fail_then_ok)
        n=$(cat "$HS/getent_count" 2>/dev/null || echo 0)
        n=$((n+1)); echo "$n" > "$HS/getent_count"
        [[ "$n" -le 9 ]] && exit 2
        exit 0 ;;
esac
exit 0
EOF

cat > "$MK/mock-aptget" <<'EOF'
#!/usr/bin/env bash
# apt-Mock: installiert curl/git real in der Inner-Fakebin (Bootstrap-Reihenfolge)
set -u
HS="${HARNESS_STATE:?}"
MK="$(dirname "$HS")"
INNERBIN_DIR="$MK/bin-inner"
echo "apt-get $*" >> "$HS/calls.log"
if [[ "${1:-}" == "install" ]]; then
    for a in "$@"; do
        if [[ "$a" == "curl" && ! -e "$INNERBIN_DIR/curl" ]]; then
            ln -sf "$MK/mock-curl" "$INNERBIN_DIR/curl"
        fi
        if [[ "$a" == "git" && ! -e "$INNERBIN_DIR/git" ]]; then
            ln -sf "$MK/mock-git" "$INNERBIN_DIR/git"
        fi
        if [[ "$a" == docker* && ! -e "$INNERBIN_DIR/docker" ]]; then
            ln -sf "$MK/mock-docker" "$INNERBIN_DIR/docker"
        fi
    done
fi
exit 0
EOF

chmod +x "$MK"/mock-* "$MK"/bin-host/* "$MK"/bin-inner/* 2>/dev/null

# ── Runner ─────────────────────────────────────────────────────────────────
reset_state() {
    rm -rf "$HS" "$MK/opt/whosatmyfeeder" "$MK/etc/systemd/system" 2>/dev/null
    mkdir -p "$HS" "$HS/templates" "$MK/etc/systemd/system" "$MK/etc/dhcp" \
        "$MK/etc/ssl/certs" "$MK/opt" "$MK/root" "$MK/var/log" "$MK/tmp"
    touch "$MK/etc/ssl/certs/ca-certificates.crt"
    echo "$CT_IP" > "$HS/ct_ip"
    echo "x86_64" > "$HS/uname_m"
    : > "$HS/ct_list"
    : > "$HS/qm_list"
    echo "getent_mode=ok" > "$HS/getent_mode"
    echo "$VER" > "$HS/rev_short"
    touch "$HS/template_downloaded"
    touch "$HS/templates/debian-13-standard_13.2-1_amd64.tar.zst"
    unseed_inner_tools
}
run_installer() {
    ( unshare -rm env -i PATH="$HOSTBIN:/usr/sbin:/usr/bin:/sbin:/bin" \
        HARNESS_STATE="$HS" HOME=/root TERM=dumb LANG=C.UTF-8 \
        bash "$SCRIPT" "$@" < /dev/null > "$CUR_DIR/out.log" 2>&1 )
    local ec=$?
    "$REAL_SLEEP" 0.1   # tee-Prozess des Installer-Logs zu Ende schreiben lassen
    echo $ec
}
run_installer_stdin() {
    local input="$1"; shift
    ( printf '%s\n' "$input" | unshare -rm env -i PATH="$HOSTBIN:/usr/sbin:/usr/bin:/sbin:/bin" \
        HARNESS_STATE="$HS" HOME=/root TERM=dumb LANG=C.UTF-8 \
        bash "$SCRIPT" "$@" > "$CUR_DIR/out.log" 2>&1 )
    local ec=$?
    "$REAL_SLEEP" 0.1
    echo $ec
}
run_installer_bash_c() { # ECHTES bash -c-Muster: Option wird als $0 geliefert
    ( unshare -rm env -i PATH="$HOSTBIN:/usr/sbin:/usr/bin:/sbin:/bin" \
        HARNESS_STATE="$HS" HOME=/root TERM=dumb LANG=C.UTF-8 \
        bash -c "$(cat "$SCRIPT")" "--status" < /dev/null > "$CUR_DIR/out.log" 2>&1 )
    local ec=$?
    "$REAL_SLEEP" 0.1
    echo $ec
}
seed_ct() { # laufender CT mit installiertem Stack + bestehender Config
    reset_state
    echo "200 running whosatmyfeeder" > "$HS/ct_list"
    echo "running" > "$HS/ct_200.status"
    echo "whosatmyfeeder" > "$HS/ct_200.hostname"
    mkdir -p "$MK/opt/whosatmyfeeder/src/.git" "$MK/etc/systemd/system" "$MK/etc" "$MK/var/log"
    seed_inner_tools
    touch "$HS/stack_up" "$HS/ws_active" "$HS/docker_active" "$HS/build_done"
    touch "$MK/etc/systemd/system/whosatmyfeeder.service"
    mkdir -p "$MK/opt/whosatmyfeeder/config"
    cat > "$MK/opt/whosatmyfeeder/docker-compose.yaml" <<COMPOSESEED
name: whosatmyfeeder

services:
  whosatmyfeeder:
    build:
      context: ./src
      dockerfile: Dockerfile
    image: whosatmyfeeder:${VER}
    ports:
      - "7766:7766"
COMPOSESEED
    cat > "$MK/opt/whosatmyfeeder/config/config.yml" <<CFGSEED
frigate:
  frigate_url: 'http://10.120.9.9:5000'
  mqtt_server: '10.120.9.8'
  mqtt_auth: true
  mqtt_username: 'birduser'
  mqtt_password: 'birdpass'
  main_topic: 'frigate'
  camera:
    - 'birdcam'
    - 'garden'
  object: 'bird'
classification:
  model: 'model.tflite'
  threshold: 0.75
webui:
  port: 7766
  host: 0.0.0.0
CFGSEED
}

CFG_PATH="$MK/opt/whosatmyfeeder/config/config.yml"
COMPOSE_PATH="$MK/opt/whosatmyfeeder/docker-compose.yaml"
UNIT_PATH="$MK/etc/systemd/system/whosatmyfeeder.service"

echo "════════════════════════════════════════════════════════════"
echo " 🧪 WhosAtMyFeeder-Proxmox Harness – $(date +%H:%M:%S)"
echo "════════════════════════════════════════════════════════════"

# ════════════════ A. Argumente & Grundlagen ════════════════
t "--help"
ec=$(run_installer --help); assert_exit 0 "$ec"
assert_out "WhosAtMyFeeder – Proxmox-Installer"
assert_out "--frigate-url"
assert_out "--update"

t "unbekannte Option"
ec=$(run_installer --schnulli); assert_exit 1 "$ec"
assert_out "Unbekannte Option: --schnulli"

t "--port ungültig"
ec=$(run_installer --port abc); assert_exit 1 "$ec"
assert_out "Ungültiger Port: 'abc'"

t "--threshold ungültig (Zahl > 1)"
ec=$(run_installer --threshold 2); assert_exit 1 "$ec"
assert_out "Ungültiger Threshold: '2'"

t "--threshold ungültig (Text)"
ec=$(run_installer --threshold hoch); assert_exit 1 "$ec"
assert_out "Ungültiger Threshold: 'hoch'"

t "--frigate-url ungültig (kein http/https)"
ec=$(run_installer --frigate-url ftp://frigate:5000); assert_exit 1 "$ec"
assert_out "Ungültige Frigate-URL"

t "--cameras mit Sonderzeichen ungültig"
ec=$(run_installer --cameras "bird cam!"); assert_exit 1 "$ec"
assert_out "Ungültiger Kameraname"

t "--version mit Leerzeichen ungültig"
ec=$(run_installer --version "abc def"); assert_exit 1 "$ec"
assert_out "Ungültige Upstream-Referenz"

t "statische IP ohne Gateway → die()"
ec=$(run_installer --ip 192.168.178.50/24); assert_exit 1 "$ec"
assert_out "verlangt --gateway"

t "\$0-Fallback (bash -c-Muster: Option als \$0)"
seed_ct
ec=$(run_installer_bash_c); assert_exit 0 "$ec"
assert_out "Status WhosAtMyFeeder"

t "nächste freie CT-ID (pct 200/201 + VM 202 belegt → 203)"
reset_state
printf '200 running foo\n201 running bar\n' > "$HS/ct_list"
printf '202 dummy_vm running 2048 32 -\n' > "$HS/qm_list"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "Nächste freie CT-ID: 203"
assert_fcontains "$HS/ct_203.create" "hostname whosatmyfeeder"

t "explizite --id belegt (CT) → die()"
reset_state
printf '200 running foo\n' > "$HS/ct_list"
echo "running" > "$HS/ct_200.status"
ec=$(run_installer --id 200); assert_exit 1 "$ec"
assert_out "ID 200 ist bereits belegt"

t "explizite --id belegt (VM) → die()"
reset_state
printf '205 dummy_vm running 2048 32 -\n' > "$HS/qm_list"
ec=$(run_installer --id 205); assert_exit 1 "$ec"
assert_out "ID 205 ist bereits belegt"

t "--storage unbekannt → die() mit pvesm-Hinweis"
reset_state
ec=$(run_installer --storage gibtsnicht); assert_exit 1 "$ec"
assert_out "Storage 'gibtsnicht' existiert nicht"

# ════════════════ B. Install End-to-End ════════════════
t "Install End-to-End (nacktes Debian: curl+git+docker bootstrappen)"
reset_state
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "Container-IP: $CT_IP"
assert_out "DNS im Container funktioniert (3x bestätigt)"
assert_out "Storage automatisch gewählt: local-lvm (Thin-Pool)"
assert_out "Template: debian-13-standard_13.2-1_amd64.tar.zst (arch amd64)"
assert_fcontains "$HS/ct_200.create" "--unprivileged 1"
assert_fcontains "$HS/ct_200.create" "nesting=1,keyctl=1"
assert_fcontains "$HS/ct_200.create" "onboot 1"
assert_fcontains "$HS/ct_200.create" "memory 2048"
assert_fcontains "$HS/ct_200.create" "swap 1024"
assert_fregex "$HS/ct_200.create" "rootfs local-lvm:10"
assert_fcontains "$HS/ct_200.create" "firewall=0"
assert_fcontains "$HS/ct_200.create" "description WhosAtMyFeeder"
assert_calls 1 "apt-get install"
assert_calls 1 "https://get.docker.com"
assert_calls 1 "git clone https://github.com/mmcc-xx/WhosAtMyFeeder.git"
assert_docker 1 "build"
assert_docker 1 "up -d --force-recreate"
assert_out "Upstream-Quelle bereit (${VER})"
assert_out "Dockerfile: libgl1 + libglib2.0-0 ergänzt"
assert_out "Settings-/Galerie-UI eingebaut (/settings, /gallery)"
assert_out "Statistik, Archiv, Benachrichtigungen, deutsche Namen & HA-Discovery eingebaut (/stats)"
assert_out "Einstellungen: http://$CT_IP:7766/settings"
assert_out "Vogel-Galerie: http://$CT_IP:7766/gallery"
assert_out "Statistik:     http://$CT_IP:7766/stats"
assert_out "Diagnose:      http://$CT_IP:7766/diagnose"
assert_out "Backup/Wartung: http://$CT_IP:7766/backup"
assert_out "App-Image whosatmyfeeder:${VER} gebaut"
assert_out "Service whosatmyfeeder läuft (systemctl is-active)"
assert_out "Compose-Service läuft (whosatmyfeeder running)"
assert_out "Web-UI antwortet (HTTP 200 auf Port 7766)"
assert_out "Vom Host erreichbar: http://$CT_IP:7766 (HTTP 200)"
assert_out "MQTT-Verbindung (noch) nicht bestätigt"
assert_out "🐦  WhosAtMyFeeder ist bereit!"
assert_out "http://$CT_IP:7766"
assert_out "Status:    bash -c"
assert_out "Update:    bash -c"
assert_out "Deinstall: bash -c"
assert_out "Upstream-Beispielwerte"

t "Compose-Datei: Build-Kontext, Image-Tag, Ports, Volumes, TZ"
assert_file "$COMPOSE_PATH"
assert_fcontains "$COMPOSE_PATH" "name: whosatmyfeeder"
assert_fcontains "$COMPOSE_PATH" "build:"
assert_fcontains "$COMPOSE_PATH" "context: ./src"
assert_fcontains "$COMPOSE_PATH" "image: whosatmyfeeder:${VER}"
assert_fcontains "$COMPOSE_PATH" "container_name: whosatmyfeeder"
assert_fcontains "$COMPOSE_PATH" "restart: unless-stopped"
assert_fcontains "$COMPOSE_PATH" "./config:/config"
assert_fcontains "$COMPOSE_PATH" "./data:/data"
assert_fcontains "$COMPOSE_PATH" '"7766:7766"'
assert_fregex "$COMPOSE_PATH" '^      - TZ='
assert_no_fcontains "$COMPOSE_PATH" "docker.sock"

t "config.yml: Default-Werte, YAML gültig strukturiert, Rechte 600"
assert_file "$CFG_PATH"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://192.168.1.75:5000'"
assert_fcontains "$CFG_PATH" "mqtt_server: '192.168.1.75'"
assert_fcontains "$CFG_PATH" "mqtt_auth: false"
assert_fcontains "$CFG_PATH" "mqtt_username: 'username'"
assert_fcontains "$CFG_PATH" "mqtt_password: 'password'"
assert_fcontains "$CFG_PATH" "main_topic: 'frigate'"
assert_fcontains "$CFG_PATH" "    - 'birdcam'"
assert_fcontains "$CFG_PATH" "object: 'bird'"
assert_fcontains "$CFG_PATH" "model: 'model.tflite'"
assert_fcontains "$CFG_PATH" "threshold: 0.7"
assert_fcontains "$CFG_PATH" "port: 7766"
assert_fcontains "$CFG_PATH" "host: 0.0.0.0"
assert_fcontains "$CFG_PATH" "ui:"
assert_fcontains "$CFG_PATH" "german_names: true"
assert_fcontains "$CFG_PATH" "archive:"
assert_fcontains "$CFG_PATH" "max_mb: 200"
assert_fcontains "$CFG_PATH" "homeassistant:"
assert_fcontains "$CFG_PATH" "discovery_prefix: 'homeassistant'"
assert_fcontains "$CFG_PATH" "notifications:"
assert_fcontains "$CFG_PATH" "digest: 'off'"
cfg_mode=$(/bin/stat -c '%a' "$CFG_PATH" 2>/dev/null || echo "?")
if [[ "$cfg_mode" == "600" ]]; then pass "config.yml chmod 600"
else fail "config.yml chmod 600 (ist $cfg_mode)"; fi

t "Dockerfile-Patch: OpenCV-Laufzeit libgl1 + libglib2.0-0 ergänzt (idempotent)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "apt-get install ffmpeg libsm6 libxext6 libgl1 libglib2.0-0"
assert_no_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "libgl1 libglib2.0-0 libgl1"

t "Settings-/Galerie-UI: Dateien, Blueprint-Registrierung, Nav-Links, Dockerfile-COPY"
SRC_DIR_T="$MK/opt/whosatmyfeeder/src"
assert_file "$SRC_DIR_T/settings_routes.py"
assert_file "$SRC_DIR_T/templates/settings.html"
assert_file "$SRC_DIR_T/templates/gallery.html"
assert_fcontains "$SRC_DIR_T/settings_routes.py" '@settings_bp.route("/settings"'
assert_fcontains "$SRC_DIR_T/settings_routes.py" '@gallery_bp.route("/gallery"'
assert_fcontains "$SRC_DIR_T/settings_routes.py" "WAMF_DISABLE_RESTART"
assert_fcontains "$SRC_DIR_T/templates/settings.html" "Speichern &amp; Neu starten"
assert_fcontains "$SRC_DIR_T/templates/settings.html" "Verbindungen testen"
assert_fcontains "$SRC_DIR_T/templates/gallery.html" "Vogel-Galerie"
assert_fcontains "$SRC_DIR_T/templates/gallery.html" "Noch keine erkannten Vögel"
assert_fcontains "$SRC_DIR_T/webui.py" "from settings_routes import settings_bp, gallery_bp"
assert_fcontains "$SRC_DIR_T/webui.py" "app.register_blueprint(settings_bp)"
assert_fcontains "$SRC_DIR_T/webui.py" "app.register_blueprint(gallery_bp)"
assert_fcontains "$SRC_DIR_T/templates/base.html" "url_for('settings.settings')"
assert_fcontains "$SRC_DIR_T/templates/base.html" "url_for('gallery.gallery')"
assert_fcontains "$SRC_DIR_T/templates/base.html" "⚙️ Einstellungen"
assert_fcontains "$SRC_DIR_T/templates/base.html" "🖼️ Galerie"
assert_fcontains "$SRC_DIR_T/Dockerfile" "COPY settings_routes.py ."
# Idempotenz: genau eine Registrierung je Blueprint
reg_count=$(/bin/grep -c "app.register_blueprint(settings_bp)" "$SRC_DIR_T/webui.py" || true)
if [[ "$reg_count" == "1" ]]; then pass "Settings-Blueprint genau 1× registriert"
else fail "Settings-Blueprint $reg_count× registriert (erwartet 1)"; fi
greg_count=$(/bin/grep -c "app.register_blueprint(gallery_bp)" "$SRC_DIR_T/webui.py" || true)
if [[ "$greg_count" == "1" ]]; then pass "Galerie-Blueprint genau 1× registriert"
else fail "Galerie-Blueprint $greg_count× registriert (erwartet 1)"; fi
div_count=$(/bin/grep -c "settings.settings" "$SRC_DIR_T/templates/base.html" || true)
if [[ "$div_count" == "1" ]]; then pass "Nav-Link Einstellungen genau 1× eingebaut"
else fail "Nav-Link Einstellungen $div_count× eingebaut (erwartet 1)"; fi
gdiv_count=$(/bin/grep -c "gallery.gallery" "$SRC_DIR_T/templates/base.html" || true)
if [[ "$gdiv_count" == "1" ]]; then pass "Nav-Link Galerie genau 1× eingebaut"
else fail "Nav-Link Galerie $gdiv_count× eingebaut (erwartet 1)"; fi

t "Erweiterungen: Module, Statistik-Template, Worker-/Namens-Hooks, Nav-Link, COPY"
assert_file "$SRC_DIR_T/wamf_core.py"
assert_file "$SRC_DIR_T/wamf_archive.py"
assert_file "$SRC_DIR_T/wamf_notify.py"
assert_file "$SRC_DIR_T/wamf_ha.py"
assert_file "$SRC_DIR_T/wamf_worker.py"
assert_file "$SRC_DIR_T/wamf_stats.py"
assert_file "$SRC_DIR_T/birdnames_de.json"
assert_file "$SRC_DIR_T/templates/stats.html"
assert_fcontains "$SRC_DIR_T/templates/stats.html" "Statistik"
assert_fcontains "$SRC_DIR_T/templates/stats.html" "CSV-Export"
assert_fcontains "$SRC_DIR_T/templates/settings.html" "Vogel-Archiv"
assert_fcontains "$SRC_DIR_T/templates/settings.html" "Benachrichtigungen"
assert_fcontains "$SRC_DIR_T/templates/settings.html" "Home-Assistant-MQTT-Discovery"
assert_fcontains "$SRC_DIR_T/webui.py" "from settings_routes import settings_bp, gallery_bp, stats_bp"
assert_fcontains "$SRC_DIR_T/webui.py" "app.register_blueprint(stats_bp)"
assert_fcontains "$SRC_DIR_T/templates/base.html" "url_for('stats.stats')"
assert_fcontains "$SRC_DIR_T/templates/base.html" "📊 Statistik"
assert_fcontains "$SRC_DIR_T/speciesid.py" "from wamf_worker import start_worker"
assert_fcontains "$SRC_DIR_T/speciesid.py" "    start_worker()"
assert_fcontains "$SRC_DIR_T/queries.py" "from wamf_core import display_name as _wamf_display_name"
assert_fcontains "$SRC_DIR_T/queries.py" "return _wamf_display_name(scientific_name, result[0])"
for f in wamf_core.py wamf_archive.py wamf_notify.py wamf_ha.py wamf_worker.py wamf_stats.py birdnames_de.json; do
    assert_fcontains "$SRC_DIR_T/Dockerfile" "COPY $f ."
done
sreg_count=$(/bin/grep -c "app.register_blueprint(stats_bp)" "$SRC_DIR_T/webui.py" || true)
if [[ "$sreg_count" == "1" ]]; then pass "Statistik-Blueprint genau 1× registriert"
else fail "Statistik-Blueprint $sreg_count× registriert (erwartet 1)"; fi
sdiv_count=$(/bin/grep -c "stats.stats" "$SRC_DIR_T/templates/base.html" || true)
if [[ "$sdiv_count" == "1" ]]; then pass "Nav-Link Statistik genau 1× eingebaut"
else fail "Nav-Link Statistik $sdiv_count× eingebaut (erwartet 1)"; fi
assert_file "$SRC_DIR_T/wamf_diag.py"
assert_file "$SRC_DIR_T/wamf_backup.py"
assert_file "$SRC_DIR_T/templates/diagnose.html"
assert_file "$SRC_DIR_T/templates/species.html"
assert_file "$SRC_DIR_T/templates/backup.html"
assert_fcontains "$SRC_DIR_T/templates/diagnose.html" "Systemschnellcheck"
assert_fcontains "$SRC_DIR_T/templates/diagnose.html" "MQTT-Mitschnitt"
assert_fcontains "$SRC_DIR_T/templates/species.html" "Verlauf:"
assert_fcontains "$SRC_DIR_T/templates/backup.html" "Backup-ZIP herunterladen"
assert_fcontains "$SRC_DIR_T/templates/gallery.html" "🔍 Filtern"
assert_fcontains "$SRC_DIR_T/webui.py" "from settings_routes import settings_bp, gallery_bp, stats_bp, diag_bp, backup_bp"
assert_fcontains "$SRC_DIR_T/webui.py" "app.register_blueprint(diag_bp)"
assert_fcontains "$SRC_DIR_T/webui.py" "app.register_blueprint(backup_bp)"
assert_fcontains "$SRC_DIR_T/templates/base.html" "url_for('diag.diagnose')"
assert_fcontains "$SRC_DIR_T/templates/base.html" "url_for('backup.backup_page')"
assert_fcontains "$SRC_DIR_T/templates/base.html" "🩺 Diagnose"
assert_fcontains "$SRC_DIR_T/templates/base.html" "💾 Backup"
for f in wamf_diag.py wamf_backup.py; do
    assert_fcontains "$SRC_DIR_T/Dockerfile" "COPY $f ."
done
dreg_count=$(/bin/grep -c "app.register_blueprint(diag_bp)" "$SRC_DIR_T/webui.py" || true)
if [[ "$dreg_count" == "1" ]]; then pass "Diagnose-Blueprint genau 1× registriert"
else fail "Diagnose-Blueprint $dreg_count× registriert (erwartet 1)"; fi
breg_count=$(/bin/grep -c "app.register_blueprint(backup_bp)" "$SRC_DIR_T/webui.py" || true)
if [[ "$breg_count" == "1" ]]; then pass "Backup-Blueprint genau 1× registriert"
else fail "Backup-Blueprint $breg_count× registriert (erwartet 1)"; fi
ddiv_count=$(/bin/grep -c "diag.diagnose" "$SRC_DIR_T/templates/base.html" || true)
if [[ "$ddiv_count" == "1" ]]; then pass "Nav-Link Diagnose genau 1× eingebaut"
else fail "Nav-Link Diagnose $ddiv_count× eingebaut (erwartet 1)"; fi
bdiv_count=$(/bin/grep -c "backup.backup_page" "$SRC_DIR_T/templates/base.html" || true)
if [[ "$bdiv_count" == "1" ]]; then pass "Nav-Link Backup genau 1× eingebaut"
else fail "Nav-Link Backup $bdiv_count× eingebaut (erwartet 1)"; fi
sw_count=$(/bin/grep -c "start_worker()" "$SRC_DIR_T/speciesid.py" || true)
if [[ "$sw_count" == "1" ]]; then pass "Worker-Start genau 1× in speciesid.py"
else fail "Worker-Start $sw_count× in speciesid.py (erwartet 1)"; fi
qname_count=$(/bin/grep -c "_wamf_display_name(scientific_name" "$SRC_DIR_T/queries.py" || true)
if [[ "$qname_count" == "2" ]]; then pass "queries.py: beide Rückgaben auf deutsche Namen umgestellt"
else fail "queries.py: $qname_count/2 Rückgaben umgestellt"; fi

t "systemd-Unit: Restart=always + Compose-Start"
assert_file "$UNIT_PATH"
assert_fcontains "$UNIT_PATH" "Restart=always"
assert_fcontains "$UNIT_PATH" "RestartSec=15"
assert_fcontains "$UNIT_PATH" "WorkingDirectory=/opt/whosatmyfeeder"
assert_fcontains "$UNIT_PATH" "ExecStartPre=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder build"
assert_fcontains "$UNIT_PATH" "ExecStart=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder up --remove-orphans"
assert_fcontains "$UNIT_PATH" "ExecStop=/usr/bin/docker compose --project-directory /opt/whosatmyfeeder stop"
assert_fcontains "$UNIT_PATH" "After=network-online.target docker.service"
assert_fcontains "$UNIT_PATH" "Requires=docker.service"
assert_fcontains "$UNIT_PATH" "WantedBy=multi-user.target"

t "Install mit Config-Flags (URL-Trailing-Slash, Auth, 2 Kameras, Threshold)"
reset_state
ec=$(run_installer --frigate-url http://10.0.0.5:5000/ --mqtt-server 10.0.0.6 \
    --mqtt-user bird --mqtt-password 's3cr3t pw' --cameras birdcam,garden --threshold 0.8)
assert_exit 0 "$ec"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://10.0.0.5:5000'"
assert_fcontains "$CFG_PATH" "mqtt_server: '10.0.0.6'"
assert_fcontains "$CFG_PATH" "mqtt_auth: true"
assert_fcontains "$CFG_PATH" "mqtt_username: 'bird'"
assert_fcontains "$CFG_PATH" "mqtt_password: 's3cr3t pw'"
assert_fcontains "$CFG_PATH" "    - 'birdcam'"
assert_fcontains "$CFG_PATH" "    - 'garden'"
assert_fcontains "$CFG_PATH" "threshold: 0.8"
assert_no_out "Upstream-Beispielwerte"

t "YAML-Escaping: Apostroph im Passwort wird verdoppelt"
reset_state
ec=$(run_installer --mqtt-password "pa'ss"); assert_exit 0 "$ec"
assert_fcontains "$CFG_PATH" "mqtt_password: 'pa''ss'"

t "Install mit --port 8776 (Host-Port, Container bleibt 7766)"
reset_state
ec=$(run_installer --port 8776); assert_exit 0 "$ec"
assert_fcontains "$COMPOSE_PATH" '"8776:7766"'
assert_fcontains "$CFG_PATH" "port: 7766"
assert_out "http://$CT_IP:8776"
assert_out "Web-UI antwortet (HTTP 200 auf Port 8776)"

t "Install mit --version (Commit-Ref) + Image-Tag vom Upstream-Commit"
reset_state
echo "abc1234" > "$HS/rev_short"
ec=$(run_installer --version 0123456789abcdef0123456789abcdef01234567); assert_exit 0 "$ec"
assert_calls 1 "checkout -f 0123456789abcdef0123456789abcdef01234567"
assert_fcontains "$COMPOSE_PATH" "image: whosatmyfeeder:abc1234"

t "Install mit statischer IP (--ip/--gateway)"
reset_state
echo "192.168.178.77" > "$HS/ct_ip"
ec=$(run_installer --ip 192.168.178.77/24 --gateway 192.168.178.1); assert_exit 0 "$ec"
assert_fcontains "$HS/ct_200.create" "ip=192.168.178.77/24,gateway=192.168.178.1"
assert_out "http://192.168.178.77:7766"

t "Install mit --tz Europe/Berlin → TZ in Compose"
reset_state
ec=$(run_installer --tz Europe/Berlin); assert_exit 0 "$ec"
assert_fcontains "$COMPOSE_PATH" "- TZ=Europe/Berlin"

t "Install --privileged → --unprivileged 0 (nur auf Wunsch)"
reset_state
ec=$(run_installer --privileged); assert_exit 0 "$ec"
assert_fcontains "$HS/ct_200.create" "--unprivileged 0"

t "Install mit --hostname vogelhaus → Hostname im CT"
reset_state
ec=$(run_installer --hostname vogelhaus); assert_exit 0 "$ec"
assert_fcontains "$HS/ct_200.create" "hostname vogelhaus"

t "Install: MQTT verbunden (Log) → ok statt Warnung"
reset_state
touch "$HS/mqtt_ok"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "MQTT verbunden – Frigate-Events können verarbeitet werden"
assert_no_out "MQTT-Verbindung (noch) nicht bestätigt"

t "Install: Web-UI antwortet mit 302 – auch ok"
reset_state
touch "$HS/web_302"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "Web-UI antwortet (HTTP 302 auf Port 7766)"

t "Install: Web-UI tot → die() mit kompletter Fehlerkette"
reset_state
touch "$HS/fail_web"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "Web-UI antwortet nicht"
assert_out "docker compose logs --tail 80"
assert_out "Installationsfehler – Exit-Code 1"

t "Install: Service fehlt im Stack → die() mit Debug-Kette"
reset_state
touch "$HS/service_down"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "Compose-Service whosatmyfeeder fehlt oder ist nicht hochgekommen"
assert_out "--project-directory /opt/whosatmyfeeder ps -a"

t "Install: Build schlägt 3x fehl → die() mit OOM/DNS-Hinweis"
reset_state
touch "$HS/build_fail"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "docker compose build nach 3 Versuchen fehlgeschlagen"
assert_out "Exit 137 = OOM"
if [[ "$(/bin/grep -c 'docker compose --project-directory' "$HS/docker_calls.log" 2>/dev/null || echo 0)" -ge 3 ]]; then
    pass "Build wurde 3x versucht"
else
    fail "Build nicht 3x versucht"
fi

t "Install: CT existiert bereits → die() mit Update-Hinweis"
reset_state
echo "200 running whosatmyfeeder" > "$HS/ct_list"
echo "running" > "$HS/ct_200.status"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "existiert bereits"
assert_out "--update"

t "Install --force: bestehender CT wird gelöscht und neu angelegt"
reset_state
echo "200 running whosatmyfeeder" > "$HS/ct_list"
echo "running" > "$HS/ct_200.status"
echo "whosatmyfeeder" > "$HS/ct_200.hostname"
ec=$(run_installer --force); assert_exit 0 "$ec"
assert_calls 1 "pct destroy 200 --purge"
assert_out "lösche und lege neu an"
assert_fcontains "$HS/ct_200.create" "hostname whosatmyfeeder"

t "Install: pct create schlägt fehl → Fehlerkette + --debug-Hinweis"
reset_state
touch "$HS/create_fail"
ec=$(run_installer); assert_exit 255 "$ec"
assert_out "Installationsfehler – Exit-Code 255"
assert_out "Fehlgeschlagener Befehl"
assert_out "--debug"
assert_out "Neu ausführen mit vollem bash -x-Trace"

t "Install: arm64-Template im Cache (Decoy) → Arch-Filter wählt amd64"
reset_state
touch "$HS/pveam_both_arch"
touch "$HS/templates/debian-13-standard_13.6-1_arm64.tar.zst"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "Host-Architektur: x86_64 → Template-Suffix 'amd64'"
assert_out "Template: debian-13-standard_13.2-1_amd64.tar.zst (arch amd64)"
if /bin/grep -q "arm64" "$HS/ct_200.create"; then fail "arm64-Rootfs angelegt (sollte amd64 sein)"
else pass "create nur mit amd64-Template"; fi

t "Install auf arm64-Host (Unicorn-sicher: wählt arm64 trotz amd64-Decoy)"
reset_state
echo "aarch64" > "$HS/uname_m"
touch "$HS/pveam_both_arch"
touch "$HS/templates/debian-13-standard_13.6-1_arm64.tar.zst"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "Host-Architektur: aarch64 → Template-Suffix 'arm64'"
assert_out "Template: debian-13-standard_13.6-1_arm64.tar.zst (arch arm64)"

t "Install: pct create Exit 0 trotz Spawn-Fail → die() mit --force-Hinweis"
reset_state
touch "$HS/spawn_fail"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "Container 200 startet nicht (pct create --start lief trotzdem Exit 0)"
assert_out "Template-Architektur passt nicht zum Host"
assert_out "Aufräumen: pct destroy 200 --purge"
assert_out "--force"

t "Install: Settings-UI-Download schlägt fehl → die()"
reset_state
touch "$HS/ui_fetch_fail"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "Settings-UI konnte nicht geladen werden"
assert_out "In-Container-Setup fehlgeschlagen"

t "Install: git clone schlägt fehl → Fehlerkette"
reset_state
touch "$HS/git_clone_fail"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "In-Container-Setup fehlgeschlagen"
assert_out "mock-git: clone fehlgeschlagen"

t "Install: DNS tot ohne Fallback-Erfolg → die() mit Diagnose"
reset_state
echo "getent_mode=fail" > "$HS/getent_mode"
ec=$(run_installer); assert_exit 1 "$ec"
assert_out "DNS im Container weiterhin ohne Funktion"
assert_out "Port 53"

t "Install: DNS-Modus fail_then_ok → Fallback greift"
reset_state
echo "getent_mode=fail_then_ok" > "$HS/getent_mode"
ec=$(run_installer); assert_exit 0 "$ec"
assert_out "DNS-Fallback aktiv und gegen DHCP-Überschreiben geschützt"

# ════════════════ C. Update ════════════════
t "--update: Config + Daten bleiben erhalten, Image wird neu gebaut"
seed_ct
ec=$(run_installer --update); assert_exit 0 "$ec"
assert_docker 1 "build"
assert_docker 1 "up -d --force-recreate"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://10.120.9.9:5000'"
assert_fcontains "$CFG_PATH" "mqtt_server: '10.120.9.8'"
assert_fcontains "$CFG_PATH" "mqtt_auth: true"
assert_fcontains "$CFG_PATH" "mqtt_username: 'birduser'"
assert_fcontains "$CFG_PATH" "mqtt_password: 'birdpass'"
assert_fcontains "$CFG_PATH" "    - 'garden'"
assert_fcontains "$CFG_PATH" "threshold: 0.75"
assert_out "Update abgeschlossen – Config und Daten (SQLite-DB) blieben erhalten."
assert_out "Bestehende Config wurde übernommen"
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "apt-get install ffmpeg libsm6 libxext6 libgl1 libglib2.0-0"
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "COPY settings_routes.py ."
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "COPY wamf_worker.py ."
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "COPY wamf_diag.py ."
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "COPY wamf_backup.py ."
assert_fcontains "$MK/opt/whosatmyfeeder/src/Dockerfile" "COPY birdnames_de.json ."
assert_fcontains "$MK/opt/whosatmyfeeder/src/webui.py" "app.register_blueprint(settings_bp)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/webui.py" "app.register_blueprint(gallery_bp)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/webui.py" "app.register_blueprint(stats_bp)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/webui.py" "app.register_blueprint(diag_bp)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/webui.py" "app.register_blueprint(backup_bp)"
assert_fcontains "$MK/opt/whosatmyfeeder/src/speciesid.py" "start_worker()"
assert_file "$MK/opt/whosatmyfeeder/src/templates/gallery.html"
assert_file "$MK/opt/whosatmyfeeder/src/templates/stats.html"
assert_file "$MK/opt/whosatmyfeeder/src/templates/diagnose.html"
assert_file "$MK/opt/whosatmyfeeder/src/templates/backup.html"
assert_file "$MK/opt/whosatmyfeeder/src/wamf_worker.py"
assert_file "$MK/opt/whosatmyfeeder/src/wamf_diag.py"
assert_file "$MK/opt/whosatmyfeeder/src/wamf_backup.py"
# Migration: alte Config (ohne neue Bereiche) bekommt die neuen Blöcke angehängt
assert_fcontains "$CFG_PATH" "ui:"
assert_fcontains "$CFG_PATH" "archive:"
assert_fcontains "$CFG_PATH" "homeassistant:"
assert_fcontains "$CFG_PATH" "notifications:"
assert_fcontains "$CFG_PATH" "german_names: true"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://10.120.9.9:5000'"
upd_reg_count=$(/bin/grep -c "app.register_blueprint(settings_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
upd_greg_count=$(/bin/grep -c "app.register_blueprint(gallery_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
upd_sreg_count=$(/bin/grep -c "app.register_blueprint(stats_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
upd_dreg_count=$(/bin/grep -c "app.register_blueprint(diag_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
upd_breg_count=$(/bin/grep -c "app.register_blueprint(backup_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
if [[ "$upd_reg_count" == "1" && "$upd_greg_count" == "1" && "$upd_sreg_count" == "1" && "$upd_dreg_count" == "1" && "$upd_breg_count" == "1" ]]; then pass "Update: alle 5 Blueprints bleiben genau 1× registriert"
else fail "Update: Blueprints settings=$upd_reg_count gallery=$upd_greg_count stats=$upd_sreg_count diag=$upd_dreg_count backup=$upd_breg_count× registriert"; fi

t "--update zweimal: Patches/Config-Migration bleiben idempotent"
seed_ct
ec=$(run_installer --update); assert_exit 0 "$ec"
ec=$(run_installer --update); assert_exit 0 "$ec"
for marker in '^ui:' '^archive:' '^homeassistant:' '^notifications:'; do
    cnt=$(/bin/grep -cE "$marker" "$CFG_PATH" || true)
    if [[ "$cnt" == "1" ]]; then pass "Config-Bereich genau 1×: $marker"
    else fail "Config-Bereich $cnt×: $marker (erwartet 1)"; fi
done
tr_count=$(/bin/grep -c "app.register_blueprint(stats_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
sg_count=$(/bin/grep -c "app.register_blueprint(gallery_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
ss_count=$(/bin/grep -c "app.register_blueprint(settings_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
td_count=$(/bin/grep -c "app.register_blueprint(diag_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
tb_count=$(/bin/grep -c "app.register_blueprint(backup_bp)" "$MK/opt/whosatmyfeeder/src/webui.py" || true)
if [[ "$tr_count" == "1" && "$sg_count" == "1" && "$ss_count" == "1" && "$td_count" == "1" && "$tb_count" == "1" ]]; then pass "Zweites Update: Blueprints weiter je 1×"
else fail "Zweites Update: Blueprints settings=$ss_count gallery=$sg_count stats=$tr_count diag=$td_count backup=$tb_count"; fi
nd_count=$(/bin/grep -c "diag.diagnose" "$MK/opt/whosatmyfeeder/src/templates/base.html" || true)
nb_count=$(/bin/grep -c "backup.backup_page" "$MK/opt/whosatmyfeeder/src/templates/base.html" || true)
if [[ "$nd_count" == "1" && "$nb_count" == "1" ]]; then pass "Zweites Update: Nav-Links Diagnose/Backup je 1×"
else fail "Zweites Update: Nav-Links diag=$nd_count backup=$nb_count"; fi
sw2_count=$(/bin/grep -c "start_worker()" "$MK/opt/whosatmyfeeder/src/speciesid.py" || true)
if [[ "$sw2_count" == "1" ]]; then pass "Zweites Update: Worker-Start genau 1×"
else fail "Zweites Update: Worker-Start $sw2_count×"; fi
dn_count=$(/bin/grep -c "COPY wamf_core.py ." "$MK/opt/whosatmyfeeder/src/Dockerfile" || true)
if [[ "$dn_count" == "1" ]]; then pass "Zweites Update: COPY wamf_core.py genau 1×"
else fail "Zweites Update: COPY wamf_core.py $dn_count×"; fi
mig_out=$(/bin/grep -c "Config um neue Bereiche ergänzt" "$CUR_DIR/out.log" || true)
if [[ "$mig_out" == "0" ]]; then pass "Zweites Update: keine erneute Migration nötig"
else fail "Zweites Update: Migration erneut gelaufen ($mig_out Log-Zeilen)"; fi

t "--update --frigate-url: nur URL ändern, Rest der Config bleibt"
seed_ct
ec=$(run_installer --update --frigate-url http://neu.local:5000); assert_exit 0 "$ec"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://neu.local:5000'"
assert_fcontains "$CFG_PATH" "mqtt_server: '10.120.9.8'"
assert_fcontains "$CFG_PATH" "mqtt_auth: true"
assert_fcontains "$CFG_PATH" "mqtt_username: 'birduser'"
assert_fcontains "$CFG_PATH" "mqtt_password: 'birdpass'"
assert_fcontains "$CFG_PATH" "    - 'birdcam'"
assert_fcontains "$CFG_PATH" "    - 'garden'"
assert_fcontains "$CFG_PATH" "threshold: 0.75"
assert_fcontains "$CFG_PATH" "ui:"
assert_fcontains "$CFG_PATH" "archive:"
assert_fcontains "$CFG_PATH" "homeassistant:"
assert_fcontains "$CFG_PATH" "notifications:"

t "--update --mqtt-no-auth --threshold 0.9 --cameras camA,camB"
seed_ct
ec=$(run_installer --update --mqtt-no-auth --threshold 0.9 --cameras camA,camB); assert_exit 0 "$ec"
assert_fcontains "$CFG_PATH" "mqtt_auth: false"
assert_fcontains "$CFG_PATH" "threshold: 0.9"
assert_fcontains "$CFG_PATH" "    - 'camA'"
assert_fcontains "$CFG_PATH" "    - 'camB'"
assert_no_fcontains "$CFG_PATH" "    - 'birdcam'"
assert_fcontains "$CFG_PATH" "frigate_url: 'http://10.120.9.9:5000'"

t "--update: Custom-Web-Port aus Config bleibt erhalten (Mapping 7766:7777)"
seed_ct
/bin/sed -i 's/^  port: 7766$/  port: 7777/' "$CFG_PATH"
ec=$(run_installer --update); assert_exit 0 "$ec"
assert_fcontains "$COMPOSE_PATH" '"7766:7777"'
assert_fcontains "$CFG_PATH" "port: 7777"

t "--update auf gestopptem CT → startet ihn selbst"
seed_ct
echo "stopped" > "$HS/ct_200.status"
/bin/sed -i 's/^200 running/200 stopped/' "$HS/ct_list"
ec=$(run_installer --update); assert_exit 0 "$ec"
assert_calls 1 "pct start 200"
assert_out "läuft nicht (Status: stopped) – starte ihn"

t "--update ohne CT → die() mit Install-Hinweis"
reset_state
ec=$(run_installer --update); assert_exit 1 "$ec"
assert_out "Kein Container mit Hostname 'whosatmyfeeder' gefunden"
assert_out "Erst installieren"

# ════════════════ D. Uninstall ════════════════
t "--uninstall --yes: CT stoppen + löschen"
seed_ct
ec=$(run_installer --uninstall --yes); assert_exit 0 "$ec"
assert_calls 1 "pct stop 200"
assert_calls 1 "pct destroy 200 --purge"
assert_no_out "200 running whosatmyfeeder"
if /bin/grep -q "^200 " "$HS/ct_list" 2>/dev/null; then fail "CT noch in ct_list"
else pass "CT aus ct_list entfernt"; fi

t "--uninstall ohne CT → nichts zu tun (exit 0)"
reset_state
ec=$(run_installer --uninstall --yes); assert_exit 0 "$ec"
assert_out "nichts zu tun"

t "--uninstall ohne --yes, stdin 'nein' → Abbruch, CT bleibt"
seed_ct
ec=$(run_installer_stdin "nein" --uninstall); assert_exit 0 "$ec"
assert_out "Abgebrochen – nichts gelöscht"
assert_calls 0 "pct destroy 200"

t "--uninstall ohne --yes, kein stdin → die() mit --yes-Hinweis"
seed_ct
( unshare -rm env -i PATH="$HOSTBIN:/usr/sbin:/usr/bin:/sbin:/bin" \
    HARNESS_STATE="$HS" HOME=/root TERM=dumb LANG=C.UTF-8 \
    bash "$SCRIPT" --uninstall < /dev/null > "$CUR_DIR/out.log" 2>&1 )
ec=$?
"$REAL_SLEEP" 0.1
assert_exit 1 "$ec"
assert_out "Keine Bestätigung erhalten"
assert_out "--uninstall --yes"

# ════════════════ E. Status ════════════════
t "--status (laufend): Service, Stack, Config, Image, MQTT, Web-UI 200"
seed_ct
touch "$HS/mqtt_ok"
ec=$(run_installer --status); assert_exit 0 "$ec"
assert_out "Container:  200 (running) – whosatmyfeeder"
assert_out "Service:   whosatmyfeeder läuft (systemctl is-active)"
assert_out "Stack:     whosatmyfeeder running"
assert_out "Frigate:   http://10.120.9.9:5000"
assert_out "MQTT:      10.120.9.8 (Auth an, User: birduser, Passwort gesetzt)"
assert_out "Kameras:   birdcam,garden | Objekt: bird | Threshold: 0.75"
assert_out "Web-Port:  7766 (Host) → 7766 (Container)"
assert_out "Image:     whosatmyfeeder:${VER}"
assert_out "MQTT:      verbunden (Frigate-Events werden verarbeitet)"
assert_out "Web-UI:    http://10.120.5.42:7766  (HTTP 200)"

t "--status: MQTT nicht verbunden → Warnung"
seed_ct
ec=$(run_installer --status); assert_exit 0 "$ec"
assert_out "MQTT:      (noch) nicht verbunden"

t "--status: Host-curl_fail → Warnung mit HTTP 000"
seed_ct
touch "$HS/host_curl_fail"
ec=$(run_installer --status); assert_exit 0 "$ec"
assert_out "HTTP-Code 000 von http://10.120.5.42:7766"

t "--status: gestoppter CT → Start-Hinweis, keine falschen Fehler"
seed_ct
echo "stopped" > "$HS/ct_200.status"
/bin/sed -i 's/^200 running/200 stopped/' "$HS/ct_list"
ec=$(run_installer --status); assert_exit 0 "$ec"
assert_out "nicht gestartet (stopped)"
assert_out "Starten:    pct start 200"

t "--status ohne CT → Hinweis + Install-Befehl (exit 0)"
reset_state
ec=$(run_installer --status); assert_exit 0 "$ec"
assert_out "Kein Container mit Hostname 'whosatmyfeeder' gefunden"

# ════════════════ Zusammenfassung ════════════════
echo "════════════════════════════════════════════════════════════"
echo " Ergebnis: $PASSED bestanden, $FAILED fehlgeschlagen"
echo "════════════════════════════════════════════════════════════"
if [[ "$FAILED" -gt 0 ]]; then
    KEEP=1   # Trap überlebt lassen – Artefakte für Fehlersuche
    echo "(Behalten für Fehlersuche: $MK)"
    exit 1
fi
exit 0
