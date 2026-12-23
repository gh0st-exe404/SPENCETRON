#!/bin/bash
# Opens the bot's browser the same way botd does (same profile, same DevTools
# port), so a window opened by a human from the desktop launcher is one the bot
# can drive afterwards, and vice versa. Usage: browser.sh [url...]
set -u

browser=""
[ -r /etc/spencetron/browser ] && browser="$(head -n 1 /etc/spencetron/browser)"
if [ -z "$browser" ] || [ ! -x "$browser" ]; then
    for candidate in /usr/bin/google-chrome-stable /usr/bin/chromium /usr/bin/chromium-browser; do
        if [ -x "$candidate" ]; then browser="$candidate"; break; fi
    done
fi
if [ -z "$browser" ] || [ ! -x "$browser" ]; then
    echo "browser.sh: no browser installed (see /etc/spencetron/browser)" >&2
    exit 127
fi

if [ -z "${CDP_PORT:-}" ]; then
    slug="${USER:-$(id -un)}"
    slug="${slug#bot-}"
    conf="/etc/spencetron/bots/${slug}.conf"
    if [ -r "$conf" ]; then
        CDP_PORT="$(sed -n 's/^CDP_PORT=\([0-9][0-9]*\)$/\1/p' "$conf" | head -n 1)"
    fi
fi

profile="${HOME}/.spencetron/chrome-profile"
mkdir -p "$profile"

set -- --user-data-dir="$profile" --no-first-run --no-default-browser-check \
    --password-store=basic --start-maximized "$@"
if [ -n "${CDP_PORT:-}" ]; then
    set -- --remote-debugging-port="$CDP_PORT" --remote-debugging-address=127.0.0.1 "$@"
fi
started=$(date +%s)
"$browser" "$@"
status=$?
# 0 = the window was closed, or the request was handed to a running browser.
[ "$status" -eq 0 ] && exit 0
[ $(( $(date +%s) - started )) -gt 20 ] && exit "$status"

# The browser died right away. Spencetron never drops the browser sandbox on its
# own; the operator can allow it (provision.sh --allow-no-sandbox), exactly as
# for the browser the bot starts itself.
if [ -e /etc/spencetron/allow-no-sandbox ]; then
    exec "$browser" --no-sandbox "$@"
fi
message="The browser did not start (exit ${status}).

If its sandbox cannot start (Ubuntu restricts user namespaces through AppArmor),
re-run in the VM:   sudo bash /opt/spencetron/vm/provision.sh --skip-packages
(it installs the AppArmor profile; --allow-no-sandbox is the last resort)."
echo "browser.sh: $message" >&2
if [ -n "${DISPLAY:-}" ] && command -v xmessage >/dev/null 2>&1; then
    xmessage -center -title "SPENCETRON browser" "$message" >/dev/null 2>&1 &
fi
exit "$status"
