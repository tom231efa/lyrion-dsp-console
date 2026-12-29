#!/bin/bash
# Installs the blind listening test add-on next to an existing Hi-Fi DSP server. Safe to run again to update.
# It adds files of its own and one include line to the nginx site; nothing of the DSP console is changed.
#
# usage: ./install.sh [--site /etc/nginx/sites-enabled/FILE] [--no-nginx]
set -euo pipefail

APP=/opt/hifi-abx
UNITS=/etc/systemd/system
SNIPPET=/etc/nginx/snippets/hifi-abx.conf
INCLUDE='    include snippets/hifi-abx*.conf;'
BACKUPS=/var/backups/hifi-abx
MUSIC=/music
SITE=""
NGINX=1

while [ $# -gt 0 ]; do
    case "$1" in
        --site) SITE="${2:?--site needs a file}"; shift 2 ;;
        --no-nginx) NGINX=0; shift ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

PACKAGE="$UNITS/hifi-abx.service.d/package.conf"
RUN_FOLDER=/etc/tmpfiles.d/hifi-abx.conf

die() { echo "install: $*" >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)

# DSP Console installed as an LMS plug-in has its programs, settings and measurements in the folders of LMS. Its panel was
# started with all of these paths; FFmpeg is still that of the system, as the one in the package cannot write WAV files.
declare -A dsp=()
for pid in $(pgrep -f '/app/web/dsp_panel\.py' || true); do
    while IFS='=' read -r -d '' name value; do
        case "$name" in HIFI_DSP_APP|HIFI_DSP_BIN|HIFI_DSP_CACHE|HIFI_DSP_DATA|HIFI_DSP_LIB|HIFI_DSP_RUN|HIFI_DSP_SCRIPTS|HIFI_DSP_SOX) dsp[$name]=$value ;; esac
    done 2>/dev/null < "/proc/$pid/environ" || true
    [ -z "${dsp[HIFI_DSP_APP]:-}" ] || break
done
run=${dsp[HIFI_DSP_RUN]:-}
unset 'dsp[HIFI_DSP_RUN]'
if [ -n "$run" ]; then dsp[HIFI_ABX_PLAYER_CAPS]="$run/player_caps.json"; fi
for name in "${!dsp[@]}"; do
    case "${dsp[$name]}" in *[\"\\]*|*[[:cntrl:]]*) die "cannot use this folder, as its name has a quote or a backslash: ${dsp[$name]}" ;; esac
    export "$name=${dsp[$name]}"
done

# ---- everything that can fail is checked before anything is changed ----
[ "$(id -u)" = 0 ] || die "run as root"
for tool in systemctl pgrep python3 ffmpeg flac curl useradd; do command -v "$tool" >/dev/null || die "missing command: $tool"; done
python3 -c 'import sys, numpy; sys.exit(sys.version_info < (3, 12))' || die "needs Python 3.12 or later with numpy"
(cd "$here" && python3 -B -c 'import sys; from hifi_abx import config; sys.exit(config.pipeline_entry() is None)') || die "DSP Console was not found; if it is installed as an LMS plug-in, LMS has to be running"
if ! systemctl is-active --quiet hifi-abx.socket && [ -n "$(ss -ltnH 'sport = :8091')" ]; then die "port 8091 is taken"; fi
if [ "$NGINX" = 1 ]; then
    command -v nginx >/dev/null || die "nginx not found; use --no-nginx to skip it"
    if [ -z "$SITE" ]; then
        mapfile -t found < <(grep -lE '^[[:space:]]*location[[:space:]]+/dsp/' /etc/nginx/sites-enabled/* 2>/dev/null || true)
        [ "${#found[@]}" = 1 ] || die "cannot tell which nginx site serves /dsp/; pass it with --site"
        SITE="${found[0]}"
    fi
    SITE=$(readlink -f "$SITE")
    grep -qE '^[[:space:]]*location[[:space:]]+/dsp/' "$SITE" || die "$SITE has no 'location /dsp/'"
    nginx -t 2>/dev/null || die "the current nginx configuration does not pass 'nginx -t'; fix that first"
fi

# ---- program ----
id hifi-abx >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin hifi-abx
systemctl stop hifi-abx.service 2>/dev/null || true
for f in $(cd "$here" && find hifi_abx -type f \( -name '*.py' -o -path '*/static/*' -o -path '*/locale/*' \)) README.md README.zh-CN.md uninstall.sh; do
    install -D -m 0644 "$here/$f" "$APP/$f"
done
chmod 0755 "$APP/uninstall.sh"
install -m 0644 "$here/deploy/hifi-abx.service" "$here/deploy/hifi-abx.socket" "$UNITS/"

# The library may be readable by one group only; the unit then joins it, with everything still mounted read-only.
if [ -d "$MUSIC" ] && [ "$(( 0$(stat -c %a "$MUSIC") & 5 ))" != 5 ]; then
    install -d "$UNITS/hifi-abx.service.d"
    printf '[Service]\nSupplementaryGroups=%s\n' "$(stat -c %G "$MUSIC")" > "$UNITS/hifi-abx.service.d/music.conf"
fi

if [ -n "$run" ]; then
    install -d "$UNITS/hifi-abx.service.d"
    { echo '[Service]'; for name in "${!dsp[@]}"; do printf 'Environment="%s=%s"\n' "$name" "${dsp[$name]//%/%%}"; done | sort; } > "$PACKAGE"
    # Only LMS may look into this folder, which is made anew at every start of the system; the add-on reads the list of players in it.
    printf 'd "%s" 0710 %s hifi-abx -\n' "${run//%/%%}" "$(stat -c %U "$run")" > "$RUN_FOLDER"
    systemd-tmpfiles --create "$RUN_FOLDER"
else
    rm -f -- "$PACKAGE" "$RUN_FOLDER"
fi

systemctl daemon-reload
systemctl reset-failed hifi-abx.service hifi-abx.socket 2>/dev/null || true
systemctl enable --quiet hifi-abx.service hifi-abx.socket
systemctl restart hifi-abx.socket
curl -fsS --max-time 20 http://127.0.0.1:8091/api/state >/dev/null || die "the service does not answer; see: journalctl -u hifi-abx"

# ---- web address ----
if [ "$NGINX" = 1 ]; then
    install -d -m 0700 "$BACKUPS"
    backup="$BACKUPS/$(basename "$SITE").$(date +%Y%m%d%H%M%S)"
    cp -p "$SITE" "$backup"
    had_snippet=0; [ -f "$SNIPPET" ] && { had_snippet=1; cp -p "$SNIPPET" "$backup.snippet"; }
    install -D -m 0644 "$here/deploy/nginx.conf" "$SNIPPET"
    if ! grep -qF 'snippets/hifi-abx*.conf' "$SITE"; then
        line=$(grep -nE '^[[:space:]]*location[[:space:]]+/dsp/' "$SITE" | head -n1 | cut -d: -f1)
        sed -i "${line}i\\
$INCLUDE\\
" "$SITE"
    fi
    if ! nginx -t 2>/dev/null; then
        cp -p "$backup" "$SITE"
        if [ "$had_snippet" = 1 ]; then cp -p "$backup.snippet" "$SNIPPET"; else rm -f "$SNIPPET"; fi
        die "nginx rejected the new address and was put back as it was; the service itself runs on 127.0.0.1:8091"
    fi
    systemctl reload nginx
fi
echo "done: open /abx/ on the DSP console's address"
