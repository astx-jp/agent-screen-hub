#!/usr/bin/env bash
set -euo pipefail
# Never source the caller's sc.conf: it can replace the fake screen with the real one.
unset SC_CONF_FILE WK_CONF_DIR
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-sc-alias.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
export WK_CONF_DIR="$TMP/config" WK_INSTALL_BIN_DIR="$TMP/bin"
[[ $("$ROOT/bin/sc" --help | head -n 1) == 'sc — '* ]]
! grep -q 'rm_f_session_scope_guard.py\|\.claude/commands/wk.md\|Keychain の API キーを渡すラッパー' "$ROOT/README.md"

for command in status new restart launch-log stale orphans rc-archive; do
  "$ROOT/bin/sc" "$command" --help > "$TMP/sc.out" 2> "$TMP/sc.err"
  "$ROOT/bin/wk" "$command" --help > "$TMP/wk.out" 2> "$TMP/wk.err"
  cmp "$TMP/sc.out" "$TMP/wk.out"
  cmp "$TMP/sc.err" "$TMP/wk.err"
done
for name in sc-req wk-req; do
  if "$ROOT/bin/$name" --prompt-file "$TMP/missing" > "$TMP/$name.out" 2> "$TMP/$name.err"; then
    echo "expected missing prompt file to fail: $name" >&2
    exit 1
  fi
done
cmp "$TMP/sc-req.out" "$TMP/wk-req.out"
cmp "$TMP/sc-req.err" "$TMP/wk-req.err"
bash "$ROOT/install.sh" --link > "$TMP/install.out"
[ "$(readlink "$ROOT/bin/wk-mcp")" = sc-mcp ]
for name in sc sc-req sc-mcp wk-mcp; do
  [ -L "$TMP/bin/$name" ]
  [ "$(readlink "$TMP/bin/$name")" = "$ROOT/bin/$name" ]
  [ -x "$TMP/bin/$name" ]
done
"$TMP/bin/sc" status --help > "$TMP/installed.out"
cmp "$TMP/installed.out" <("$ROOT/bin/wk" status --help)
echo 'sc aliases and isolated installation: ok'
