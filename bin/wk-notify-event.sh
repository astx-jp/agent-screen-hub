#!/usr/bin/env bash
# Optional notifications for session waits and completed headless runs.
# _lib.sh adds Slack and is not part of the public copy. Without it, this file
# loads the configuration and sends the macOS notification itself.
here="$(cd "$(dirname "$0")" && pwd)"

# sc and sc-spawner export WK_CONF_DIR and SC_CONF_FILE even when sc.conf does not
# exist, so the legacy ~/.config/wk/wk.conf has to be looked up here.
conf_dir="${WK_CONF_DIR:-$HOME/.config/sc}"
conf="${SC_CONF_FILE:-$conf_dir/sc.conf}"
if [ ! -f "$conf" ]; then
  if [ -f "$conf_dir/wk.conf" ]; then conf="$conf_dir/wk.conf"
  elif [ "$conf_dir" = "$HOME/.config/sc" ] && [ -f "$HOME/.config/wk/wk.conf" ]; then
    conf="$HOME/.config/wk/wk.conf"
  fi
fi

if [ -f "$here/_lib.sh" ]; then
  SC_CONF_FILE="$conf"
  . "$here/_lib.sh"
else
  if [ -f "$conf" ]; then . "$conf"; fi
  notify() { # $1=title $2=body
    /usr/bin/osascript -e 'on run argv' \
      -e 'display notification (item 2 of argv) with title (item 1 of argv)' \
      -e 'end run' "$1" "$2" >/dev/null 2>&1
  }
fi

[ "${WK_NOTIFY_EVENTS:-0}" = 1 ] || exit 0
# Callers discard the output, so failures are kept in a log.
umask 077
log="${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}/notify.log"
mkdir -p "$(dirname "$log")" 2>/dev/null
notify "agent-wk" "$1" "$log"
status=$?
if [ "$status" -ne 0 ]; then
  printf '%s ERROR: notification failed: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >> "$log"
fi
exit "$status"
