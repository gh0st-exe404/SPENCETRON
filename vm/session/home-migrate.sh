#!/bin/bash
# Spencetron was called NeonGrid. This moves what a NeonGrid installation left in
# the CURRENT user's home to the Spencetron names:
#
#   ~/.neongrid/  ->  ~/.spencetron/     (browser profile with its logins, inbox,
#                                        terminal transcript); ~/.neongrid stays
#                                        behind as a link, so paths in old chat
#                                        transcripts and brain files keep working.
#                                        The moved directory carries the marker
#                                        .legacy-link: a run that finds the marker
#                                        but no ~/.neongrid (interrupted between
#                                        the move and the link, link deleted)
#                                        creates the link again.
#   the NeonGrid launchers, autostart entries and the defaults stamp are removed;
#   bot-defaults.sh writes the Spencetron ones at the next desktop start.
#
# Always runs as the bot user, never as root (a bot that plants links in its own
# home must not be able to redirect a root write): provisioning pipes it to
# `runuser -u bot-<slug> -- bash -s`, desktop-session.sh calls it before every
# desktop start. Idempotent, and a no-op (a few stat calls) once it is done.
#
# Exit codes: 0 done / nothing to do, 1 something could not be moved or the
# link could not be created (said on stderr; run again), 3 both ~/.neongrid and
# ~/.spencetron hold data (nothing is touched then: merging two browser profiles
# would be a guess).
set -u

: "${HOME:?HOME not set}"
if [ "$(id -u)" = "0" ] && [ "${SPENCETRON_ALLOW_ROOT:-}" != "1" ]; then
    echo "home-migrate: refusing to run as root" >&2
    exit 1
fi

old="${HOME}/.neongrid"
new="${HOME}/.spencetron"
# "this directory was ~/.neongrid": written into it right before the move, so
# the missing compatibility link can be told from a home that never had one
marker=".legacy-link"
status=0
moved=0

# Only what the session scripts create by themselves: empty inbox/, empty
# chrome-profile/, an empty terminal.log.
new_is_empty_skeleton() {
    [ -d "$new" ] && [ ! -L "$new" ] || return 1
    [ -z "$(find "$new" -mindepth 1 \
        ! \( -type d -path "$new/inbox" \) \
        ! \( -type d -path "$new/chrome-profile" \) \
        ! \( -type f -path "$new/terminal.log" -size 0 \) \
        -print 2>/dev/null | head -n 1)" ]
}

if [ -d "$old" ] && [ ! -L "$old" ]; then
    if [ -L "$new" ] && [ ! -e "$new" ]; then
        rm -f "$new"                      # dangling link
    fi
    if new_is_empty_skeleton; then
        rm -f "$new/terminal.log"
        rmdir "$new/inbox" "$new/chrome-profile" 2>/dev/null
        rmdir "$new" 2>/dev/null
    fi
    if [ ! -e "$new" ] && [ ! -L "$new" ]; then
        : > "$old/$marker" 2>/dev/null || true
        if mv "$old" "$new"; then
            moved=1
            # the browser is not running (its desktop is down): stale instance locks
            rm -f "$new/chrome-profile/SingletonLock" "$new/chrome-profile/SingletonSocket" \
                "$new/chrome-profile/SingletonCookie" 2>/dev/null
            echo "home-migrate: moved ~/.neongrid to ~/.spencetron"
        else
            echo "home-migrate: could not move $old to $new" >&2
            status=1
        fi
    else
        echo "home-migrate: both $old and $new contain data; nothing was moved. Merge them by hand (the browser profile is chrome-profile/), then remove $old." >&2
        status=3
    fi
fi

# Compatibility link for paths that were written down under the old name:
# right after the move, and again whenever a moved directory has lost it.
if [ ! -e "$old" ] && [ ! -L "$old" ] && [ -d "$new" ] && [ ! -L "$new" ] \
    && { [ "$moved" = 1 ] || [ -f "$new/$marker" ]; }; then
    if ln -s .spencetron "$old" 2>/dev/null; then
        [ "$moved" = 1 ] || echo "home-migrate: created the missing link ~/.neongrid -> ~/.spencetron"
    else
        echo "home-migrate: could not create the link $old -> .spencetron; paths under ~/.neongrid in old transcripts and brain files do not resolve until it exists" >&2
        status=1
    fi
fi

# Desktop defaults written by NeonGrid's bot-defaults.sh. Exactly its file
# names, nothing else that happens to be called neongrid-*.
removed=0
for legacy in \
    "${HOME}/.config/neongrid-defaults-version" \
    "${HOME}/.config/autostart/neongrid-init.desktop" \
    "${HOME}/.config/autostart/neongrid-terminal.desktop" \
    "${HOME}/Desktop/neongrid-browser.desktop" \
    "${HOME}/Desktop/neongrid-terminal.desktop" \
    "${HOME}/Desktop/neongrid-bot-terminal.desktop" \
    "${HOME}/.local/share/applications/neongrid-browser.desktop"; do
    if [ -f "$legacy" ] || [ -L "$legacy" ]; then
        rm -f "$legacy" && removed=$((removed + 1))
    fi
done
if [ "$removed" -gt 0 ]; then
    # the files that only POINT at the old names (mimeapps.list, the browser
    # helper, the wallpaper setting) are rewritten by bot-defaults.sh: make sure
    # it does not consider this home done
    rm -f "${HOME}/.config/spencetron-defaults-version"
    echo "home-migrate: removed $removed NeonGrid launcher/autostart file(s)"
fi
exit "$status"
