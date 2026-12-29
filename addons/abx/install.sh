#!/bin/bash
# Installs the blind listening test add-on next to an existing Hi-Fi DSP server. Safe to run again to update.
# It adds files of its own; the DSP console and the sites of nginx are not changed.
#
# usage: ./install.sh
set -euo pipefail

APP=/opt/hifi-abx
UNITS=/etc/systemd/system
SNIPPET=/etc/nginx/snippets/hifi-abx.conf
INCLUDE='include snippets/hifi-abx*.conf;'
MARK='# Blind listening test add-on. Without the service only this path answers 502.'  # first line of the snippet, also in uninstall.sh
[ $# = 0 ] || { echo "usage: $0" >&2; exit 2; }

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
port=9000
if [ -n "$run" ]; then
    port=$(python3 -I -c 'import json, sys; print(int(json.load(open(sys.argv[1]))["http_port"]))' "$run/server.json" 2>/dev/null || echo 9000)
    dsp[HIFI_ABX_LMS_PORT]=$port
    dsp[HIFI_ABX_PLAYER_CAPS]="$run/player_caps.json"
fi
for name in "${!dsp[@]}"; do
    case "${dsp[$name]}" in *[\"\\]*|*[[:cntrl:]]*) die "cannot use this folder, as its name has a quote or a backslash: ${dsp[$name]}" ;; esac
    export "$name=${dsp[$name]}"
done

# ---- everything that can fail is checked before anything is changed ----
[ "$(id -u)" = 0 ] || die "run as root"
for tool in systemctl pgrep python3 ffmpeg flac curl useradd; do command -v "$tool" >/dev/null || die "missing command: $tool"; done
python3 -c 'import sys, numpy; sys.exit(sys.version_info < (3, 12))' || die "needs Python 3.12 or later with numpy"
(cd "$here" && python3 -B -c 'import sys; from hifi_abx import config; sys.exit(config.pipeline_entry() is None)') || die "DSP Console was not found; if it is installed as an LMS plug-in, LMS has to be running, and not in a container"
folders=$(cd "$here" && python3 -B -c 'from hifi_abx.lms import Lms; print(*Lms().music_folders(), sep="\n")' 2>/dev/null) || die "Lyrion Music Server does not answer on port $port; it has to be running, without a password"
if ! systemctl is-active --quiet hifi-abx.socket && [ -n "$(ss -ltnH 'sport = :8091')" ]; then die "port 8091 is taken"; fi
nginx=0
if command -v nginx >/dev/null; then
    nginx=1
    nginx -t 2>/dev/null || die "the current nginx configuration does not pass 'nginx -t'; fix that first"
    ! [ -e "$SNIPPET" ] || [ "$(head -n 1 -- "$SNIPPET")" = "$MARK" ] || die "$SNIPPET is not from this add-on"
fi

# ---- program ----
id hifi-abx >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin hifi-abx
systemctl stop hifi-abx.service 2>/dev/null || true
for f in $(cd "$here" && find hifi_abx -type f \( -name '*.py' -o -path '*/static/*' -o -path '*/locale/*' \)) README.md README.zh-CN.md uninstall.sh; do
    install -D -m 0644 "$here/$f" "$APP/$f"
done
chmod 0755 "$APP/uninstall.sh"
install -m 0644 "$here/deploy/hifi-abx.service" "$here/deploy/hifi-abx.socket" "$UNITS/"

# Music that only a group may read: the unit joins that group, with everything still mounted read-only.
[ -n "$folders" ] || echo "note: Lyrion Music Server has no music folder yet; run this again once it has one"
groups=$(while IFS= read -r dir; do
    dir=$(realpath -m -- "${dir:-/}")
    need=5
    while [ -d "$dir" ]; do
        mode=$(( 0$(stat -c %a "$dir") ))
        if [ $(( mode & need )) != "$need" ] && [ $(( mode >> 3 & need )) = "$need" ]; then stat -c %g "$dir"; fi
        [ "$dir" != / ] || break
        dir=$(dirname "$dir")
        need=1
    done
done <<< "$folders" | sed '/^0$/d' | sort -u | paste -sd ' ')  # never the group of root
if [ -n "$groups" ]; then
    install -d "$UNITS/hifi-abx.service.d"
    printf '[Service]\nSupplementaryGroups=%s\n' "$groups" > "$UNITS/hifi-abx.service.d/music.conf"
else
    rm -f -- "$UNITS/hifi-abx.service.d/music.conf"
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
echo "done: the page is at http://127.0.0.1:8091/ on this machine"
[ "$nginx" = 1 ] || exit 0
before=$(cat "$SNIPPET" 2>/dev/null || true)
install -D -m 0644 "$here/deploy/nginx.conf" "$SNIPPET"
if ! nginx -t 2>/dev/null; then
    if [ -n "$before" ]; then printf '%s\n' "$before" > "$SNIPPET"; else rm -f -- "$SNIPPET"; fi
    die "nginx rejects $here/deploy/nginx.conf, so nothing was changed there"
fi
systemctl reload nginx
if nginx -T 2>/dev/null | grep -E '^[^#]*include[[:space:]]+snippets/hifi-abx' >/dev/null; then
    echo "and at /abx/ of the nginx site that has the line '$INCLUDE'"
else
    echo "To have it at /abx/ of an nginx site, put the line '$INCLUDE' into its server block and reload nginx."
fi
