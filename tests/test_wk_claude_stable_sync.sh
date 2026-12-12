#!/bin/bash
# claude-stable-sync.sh: brew の版が変わっても固定パスが残り、中身が新しい版へ追随すること。
# 偽の claude（ad-hoc 署名した /bin/echo の複製）と一時ディレクトリだけを使う。
set -euo pipefail
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/claude-stable.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM

mkdir -p "$TMP/cask/1.0" "$TMP/cask/2.0" "$TMP/bin"
# 版ごとに別の実行ファイルを使い、実体を区別する。
cp /bin/echo "$TMP/cask/1.0/claude"; cp /bin/cat "$TMP/cask/2.0/claude"
for v in 1.0 2.0; do codesign -f -s - "$TMP/cask/$v/claude" >/dev/null 2>&1; done
ln -s "$TMP/cask/1.0/claude" "$TMP/brew-claude"

export CLAUDE_STABLE_NO_PROBE=1   # 許可の確認（モデル呼び出し）は走らせない
export CLAUDE_STABLE_SRC_LINK="$TMP/brew-claude"
export CLAUDE_STABLE_DIR="$TMP/stable"
export CLAUDE_STABLE_BIN_LINK="$TMP/bin/claude"
SYNC="$ROOT/bin/claude-stable-sync.sh"
DEST="$TMP/stable/claude"

fail() { echo "FAIL: $*" >&2; exit 1; }
ino() { stat -f %i "$1"; }

# 1. 初回: 固定パスに 1.0 と同じ実体ができる。--link なしでは bin 側を変えない。
"$SYNC" >/dev/null
[ "$(ino "$DEST")" = "$(ino "$TMP/cask/1.0/claude")" ] || fail "初回: 固定パスが 1.0 の実体と違う"
[ ! -e "$TMP/bin/claude" ] || fail "--link なしで bin 側を作った"

# 2. 変更なし: 2 回目は何も出力せず、実体も同じ。
out="$("$SYNC")"
[ -z "$out" ] || fail "変更が無いのに出力した: $out"

# 3. 版が変わる（brew upgrade 相当）: 固定パスは同じまま 2.0 の実体になる。
ln -sfn "$TMP/cask/2.0/claude" "$TMP/brew-claude"
"$SYNC" >/dev/null
[ "$(ino "$DEST")" = "$(ino "$TMP/cask/2.0/claude")" ] || fail "更新後: 固定パスが 2.0 の実体と違う"

# 4. --link: bin 側が固定パスを指す。
"$SYNC" --link >/dev/null
[ "$(readlink "$TMP/bin/claude")" = "$DEST" ] || fail "--link: bin 側が固定パスを指していない"

# 5. brew の旧版ディレクトリが消えても、固定パスは動く。
rm -r "$TMP/cask/1.0"
"$DEST" /dev/null || fail "旧版を消した後に固定パスが動かない"

# 6. 署名が壊れた版は反映しない（固定パスは直前の版のまま）。
mkdir "$TMP/cask/3.0"; cp /bin/pwd "$TMP/cask/3.0/claude"; codesign -f -s - "$TMP/cask/3.0/claude" >/dev/null 2>&1
printf 'x' >> "$TMP/cask/3.0/claude"
ln -sfn "$TMP/cask/3.0/claude" "$TMP/brew-claude"
if "$SYNC" >/dev/null 2>&1; then fail "壊れた署名を反映した"; fi
[ "$(ino "$DEST")" = "$(ino "$TMP/cask/2.0/claude")" ] || fail "壊れた署名の後に固定パスが変わった"

echo "ok"
