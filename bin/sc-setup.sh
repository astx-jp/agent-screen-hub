#!/usr/bin/env bash
set -euo pipefail
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
case "${1:-}" in
  -h|--help) [ "$#" -eq 1 ] || exit 1; echo 'usage: sc setup [--load-agent]'; exit 0 ;;
  '') [ "$#" -eq 0 ] || exit 1 ;;
  --load-agent) [ "$#" -eq 1 ] || exit 1 ;;
  *) echo 'usage: sc setup [--load-agent]' >&2; exit 1 ;;
esac
# The formula supplies its stable opt path so launchd survives brew upgrades.
if [ -z "${WK_INSTALL_BIN_DIR:-}" ]; then
  if [ -f "$root/.setup-bin-dir" ]; then
    IFS= read -r WK_INSTALL_BIN_DIR < "$root/.setup-bin-dir"
  else
    WK_INSTALL_BIN_DIR="$root/bin"
  fi
  export WK_INSTALL_BIN_DIR
fi
export SC_SETUP_MODE=1
launchagents="${WK_LAUNCHAGENTS_DIR:-$HOME/Library/LaunchAgents}"
export WK_LEGACY_LAUNCHAGENTS_DIR="$launchagents"
# A plist in LaunchAgents can start at the next login even without bootstrap.
export WK_LAUNCHAGENTS_DIR="${SC_SETUP_RENDER_DIR:-$HOME/.config/sc/launchagents}"
bash "$root/install.sh"
if [ "${1:-}" = --load-agent ]; then
  # launchd opens these log paths before starting the spawner.
  mkdir -p "$HOME/.local/share/wk-spawn"
  export WK_LAUNCHAGENTS_DIR="$launchagents"
  bash "$root/install.sh" --load-agent
fi
