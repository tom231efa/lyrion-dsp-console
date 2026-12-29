#!/bin/bash
# Removes the blind listening test add-on completely. Asks first unless called with --yes.
set -euo pipefail

SNIPPET=/etc/nginx/snippets/hifi-abx.conf
BACKUPS=/var/backups/hifi-abx
OWN=(/opt/hifi-abx /var/cache/hifi-abx /var/lib/hifi-abx /etc/systemd/system/hifi-abx.service.d)
UNITS=(/etc/systemd/system/hifi-abx.service /etc/systemd/system/hifi-abx.socket /etc/tmpfiles.d/hifi-abx.conf)

[ "$(id -u)" = 0 ] || { echo "uninstall: run as root" >&2; exit 1; }
echo "This removes:"
printf '  %s\n' "${OWN[@]}" "${UNITS[@]}" "$SNIPPET" "the include line in the nginx site" "the user hifi-abx"
echo "Backups of the nginx site stay in $BACKUPS."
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

if [ -d /etc/nginx ]; then
    while IFS= read -r site; do
        install -d -m 0700 "$BACKUPS"
        backup="$BACKUPS/$(basename "$site").$(date +%Y%m%d%H%M%S)"
        cp -p "$site" "$backup"
        line=$(grep -nF 'snippets/hifi-abx*.conf' "$site" | head -n1 | cut -d: -f1)
        # The installer put a blank line after its own; take both out so the site is as it was.
        if [ -z "$(sed -n "$((line + 1))p" "$site")" ]; then sed -i "${line},$((line + 1))d" "$site"; else sed -i "${line}d" "$site"; fi
        if ! nginx -t 2>/dev/null; then
            cp -p "$backup" "$site"
            echo "uninstall: nginx rejected the edited $site; it was put back, please remove the include line by hand" >&2
        fi
    done < <(grep -RlF 'snippets/hifi-abx*.conf' /etc/nginx 2>/dev/null | xargs -r -d '\n' readlink -f | sort -u)
fi
rm -f -- "$SNIPPET" "${UNITS[@]}"
if command -v nginx >/dev/null && nginx -t 2>/dev/null; then systemctl reload nginx || true; fi

for dir in "${OWN[@]}"; do
    if [ -d "$dir" ] && [ ! -L "$dir" ]; then rm -r -- "$dir"; fi
done
systemctl daemon-reload
if id hifi-abx >/dev/null 2>&1; then userdel hifi-abx; fi
echo "removed"
