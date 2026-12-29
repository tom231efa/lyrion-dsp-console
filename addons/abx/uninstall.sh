#!/bin/bash
# Removes the blind listening test add-on completely. Asks first unless called with --yes.
set -euo pipefail

SNIPPET=/etc/nginx/snippets/hifi-abx.conf
MARK='# Blind listening test add-on. Without the service only this path answers 502.'  # first line of the snippet, also in install.sh
OWN=(/opt/hifi-abx /var/cache/hifi-abx /var/lib/hifi-abx /etc/systemd/system/hifi-abx.service.d)
UNITS=(/etc/systemd/system/hifi-abx.service /etc/systemd/system/hifi-abx.socket /etc/tmpfiles.d/hifi-abx.conf)

[ "$(id -u)" = 0 ] || { echo "uninstall: run as root" >&2; exit 1; }
echo "This removes:"
printf '  %s\n' "${OWN[@]}" "${UNITS[@]}" "$SNIPPET" "the user hifi-abx"
echo "The line 'include snippets/hifi-abx*.conf;' in a site of nginx stays; it has no effect any more."
if [ "${1:-}" != --yes ]; then
    read -r -p "Continue? [y/N] " answer
    [ "$answer" = y ] || exit 1
fi

# Stopping the service hands the player back; start it first if an earlier test was left unfinished.
if compgen -G '/var/lib/hifi-abx/restore-*.json' >/dev/null; then systemctl start hifi-abx.service || true; fi
systemctl disable --now --quiet hifi-abx.socket hifi-abx.service 2>/dev/null || true
if compgen -G '/var/lib/hifi-abx/restore-*.json' >/dev/null; then
    echo "note: a player could not be reached; remove the item named ABX from its queue by hand" >&2
fi

rm -f -- "${UNITS[@]}"
if [ -f "$SNIPPET" ] && [ "$(head -n 1 -- "$SNIPPET")" = "$MARK" ]; then
    rm -f -- "$SNIPPET"
    if command -v nginx >/dev/null; then
        # A site that names the file itself, without the asterisk, needs it to be there.
        nginx -t 2>/dev/null || { printf '%s\n' "$MARK" > "$SNIPPET"; echo "note: $SNIPPET stays with only a comment in it, as nginx may need the file"; }
        systemctl reload nginx || true
    fi
fi

for dir in "${OWN[@]}"; do
    if [ -d "$dir" ] && [ ! -L "$dir" ]; then rm -r -- "$dir"; fi
done
systemctl daemon-reload
if id hifi-abx >/dev/null 2>&1; then userdel hifi-abx; fi
echo "removed"
