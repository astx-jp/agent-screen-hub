#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -P "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/scs.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home" USER=setup_test
unset WK_CONF_DIR SC_CONF_FILE WK_INSTALL_BIN_DIR WK_LAUNCHAGENTS_DIR
export WK_LAUNCHDAEMONS_DIR="$TMP/daemons"
mkdir -p "$HOME" "$TMP/fake" "$WK_LAUNCHDAEMONS_DIR"
export PATH="$TMP/fake:$PATH" LOG="$TMP/launchctl.log"
cat > "$TMP/fake/launchctl" <<'SH'
#!/bin/bash
printf '%s\n' "$*" >> "$LOG"
case "$1" in
  print) case "$*" in *sc-spawner*) [ "${FAKE_LOADED:-0}" = 1 ] && exit 0;; esac; exit 1;;
  bootstrap) [ "${FAKE_BOOTSTRAP_FAIL:-0}" = 1 ] && exit 125; exit 0;; *) exit 1;;
esac
SH
chmod +x "$TMP/fake/launchctl"
"$ROOT/bin/sc" setup > "$TMP/out"
conf="$HOME/.config/sc/projects.conf"
plist="$HOME/Library/LaunchAgents/com.setup-test.sc-spawner.plist"
staged="$HOME/.config/sc/launchagents/com.setup-test.sc-spawner.plist"
[ -f "$conf" ]
[ -f "$staged" ]
[ ! -e "$plist" ]
[ ! -e "$HOME/.config/sc/launchagents/com.setup-test.sc-mcp.plist" ]
[ ! -e "$HOME/.config/sc/mcp-token" ]
grep -F "$ROOT/bin/sc-spawner.sh" "$staged" >/dev/null
! grep -q '^bootstrap ' "$LOG"
WK_INSTALL_BIN_DIR="$ROOT/bin" bash "$ROOT/install.sh" --render-only "$TMP/rendered" > "$TMP/out"
mcp_plist="$TMP/rendered/com.setup-test.sc-mcp.plist"
[ -f "$mcp_plist" ]
grep -F "$ROOT/bin/sc-mcp" "$mcp_plist" >/dev/null
[ ! -e "$HOME/Library/LaunchAgents" ]
printf 'custom config\n' > "$conf"
mkdir -p "$(dirname "$plist")"
printf 'custom plist\n' > "$plist"
printf 'previous candidate\n' > "$plist.new"
"$ROOT/bin/sc" setup --load-agent > "$TMP/out"
[ "$(cat "$conf")" = 'custom config' ]
[ "$(cat "$plist")" = 'custom plist' ]
[ "$(cat "$plist.new")" = 'previous candidate' ]
[ -f "$plist.new.1" ]
[ "$(find "$(dirname "$plist")" -name '*.plist' | wc -l | tr -d ' ')" = 1 ]
grep -q '^bootstrap ' "$LOG"
[ -d "$HOME/.local/share/wk-spawn" ]
[ "$(cat "$plist")" = 'custom plist' ]
: > "$LOG"
touch "$HOME/Library/LaunchAgents/com.setup-test.wk-spawner.plist"
"$ROOT/bin/sc" setup --load-agent > "$TMP/out"
! grep -q '^bootstrap ' "$LOG"
if "$ROOT/bin/sc" setup --wrong > "$TMP/out" 2>&1; then exit 1; fi
"$ROOT/bin/sc" setup --help > "$TMP/out"
grep -q -- '--load-agent' "$TMP/out"
mkdir -p "$TMP/pkg" "$TMP/opt/bin"
cp -R "$ROOT/bin" "$ROOT/config" "$ROOT/hooks" "$ROOT/launchagents" "$ROOT/install.sh" "$TMP/pkg/"
printf '%s\n' "$TMP/opt/bin" > "$TMP/pkg/.setup-bin-dir"
export HOME="$TMP/home2"
mkdir -p "$HOME"
"$TMP/pkg/bin/sc" setup > "$TMP/out"
grep -F "$TMP/opt/bin/sc-spawner.sh" "$HOME/.config/sc/launchagents/com.setup-test.sc-spawner.plist" >/dev/null
export HOME="$TMP/home3"
mkdir -p "$HOME/.config/sc"
ln -s "$TMP/missing-config" "$HOME/.config/sc/projects.conf"
"$ROOT/bin/sc" setup > "$TMP/out"
[ -L "$HOME/.config/sc/projects.conf" ]
[ ! -e "$TMP/missing-config" ]
export HOME="$TMP/home4"
mkdir -p "$HOME"
: > "$LOG"
"$ROOT/bin/sc" setup --load-agent > "$TMP/out"
[ -f "$HOME/Library/LaunchAgents/com.setup-test.sc-spawner.plist" ]
grep -q '^bootstrap ' "$LOG"
: > "$LOG"
FAKE_LOADED=1 "$ROOT/bin/sc" setup --load-agent > "$TMP/out"
! grep -q '^bootstrap ' "$LOG"
export HOME="$TMP/home5"
mkdir -p "$HOME"
rc=0
FAKE_BOOTSTRAP_FAIL=1 "$ROOT/bin/sc" setup --load-agent > "$TMP/out" 2>&1 || rc=$?
[ "$rc" != 0 ]
grep -q '次に画面へログインした時' "$TMP/out"
grep -q "sc setup --load-agent' をやり直" "$TMP/out"
echo 'setup: ok'
