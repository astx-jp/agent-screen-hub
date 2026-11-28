#!/bin/bash
# bin/version-watch.sh の回帰テスト (2026-11-03: 更新のたびに再起動が保留され ENOENT になった件)。
#  1. Capacity 行から稼働中セッション数を読み、稼働中があっても版変更で再起動する (2026-11-04)
#  2. 未読ログが大きく先頭に ENOENT があっても検知できる (旧: grep -q + pipefail の SIGPIPE で取りこぼし)
#  3. 旧版の実体パスが消えても、現行版へのリンクが張られる / 宙に浮いたら張り直す
# ホスト・launchd・通知には触れない(HOME・各パスを一時ディレクトリへ向け、kickstart はスタブ)。
set -euo pipefail
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/version-watch-test.XXXXXX")"
T="$(cd -P "$T" && pwd)"   # macOS の /var -> /private/var を解決済みにする(readlink -f と揃える)
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

export HOME="$T/home" CRC_HOME="$T/crc" CRC_HOST_LOG="$T/host.log" CRC_HOST_ERR="$T/host.err.log" CRC_NO_NOTIFY=1 CRC_HOST_PATTERN="no-such-host-$$-process"
export CRC_CLAUDE_LINK="$T/bin/claude" CRC_KICKSTART_CMD="$T/kick.sh"
mkdir -p "$HOME" "$CRC_HOME" "$T/bin" "$T/cask/1.0" "$T/cask/2.0"
: >"$T/cask/1.0/claude"; : >"$T/cask/2.0/claude"
printf '#!/bin/bash\necho kicked >>"%s/kick.log"\n' "$T" >"$T/kick.sh"; chmod +x "$T/kick.sh"

reset_state() { rm -rf "$CRC_HOME"/.[a-z]* "$CRC_HOME/logs" "$T/kick.log"; : >"$CRC_HOST_LOG"; }
run_watch() { bash "$ROOT/bin/version-watch.sh"; }
use_version() { ln -sfn "$T/cask/$1/claude" "$T/bin/claude"; }

# --- 1. Capacity: 3/32 で版が変わった -> 数字を読み、保留せず再起動する(切った件数を残す)
reset_state; use_version 1.0; run_watch                    # baseline
use_version 2.0; echo "    Capacity: 3/32 · New sessions" >"$CRC_HOST_LOG"
run_watch
grep -q 'セッション3件を切って再起動した' "$CRC_HOME/logs/watch.log" || fail "切った件数が watch.log に無い: $(cat "$CRC_HOME/logs/watch.log")"
grep -q unknown "$CRC_HOME/logs/watch.log" && fail "unknown と出た"
[ -e "$T/kick.log" ] || fail "稼働中3件でも版変更なら再起動するはずが、しなかった"
grep -q 'deferred' "$CRC_HOME/logs/watch.log" && fail "保留した"
[ "$(cat "$CRC_HOME/.last-daemon-version")" = "$T/cask/2.0/claude" ] || fail "再起動後に状態ファイルが新版でない"

# --- 1b. Capacity: 0/32 でも再起動する(件数の文言は付かない)
reset_state; use_version 1.0; run_watch
use_version 2.0; echo "    Capacity: 0/32 · New sessions" >"$CRC_HOST_LOG"
run_watch
[ -e "$T/kick.log" ] || fail "稼働中0件なのに再起動しなかった"
grep -q '切って' "$CRC_HOME/logs/watch.log" && fail "0件なのに切った旨が出た"

# --- 2. ENOENT が大きな未読ログの先頭にある(SIGPIPE 経路)
reset_state; use_version 2.0; run_watch                    # baseline (2.0)
{
  echo "Session failed: spawn error: ENOENT: no such file or directory, posix_spawn '$T/Caskroom/claude-code@latest/1.0/claude'"
  head -c 3000000 < <(yes "    Capacity: 5/32 · filler line to make the unread chunk large")
} >"$CRC_HOST_LOG"
run_watch
[ -e "$T/kick.log" ] || fail "大きい未読ログ先頭の ENOENT を検知できなかった"

# --- 3. 旧版パスの保持: 旧版ディレクトリが消えたら現行版へのリンクを張る
reset_state; use_version 1.0; run_watch                    # baseline = 1.0
use_version 2.0; rm -rf "$T/cask/1.0"
echo "    Capacity: 2/32" >"$CRC_HOST_LOG"
run_watch
[ -L "$T/cask/1.0" ] && [ "$(readlink "$T/cask/1.0")" = "$T/cask/2.0" ] || fail "旧版パスへのリンクが張られていない"
[ -e "$T/cask/1.0/claude" ] || fail "旧版パス経由で実行ファイルに届かない"
# 再起動前に (kickstart 失敗で状態が旧版のまま残る場合) 次の更新: 2.0 -> 3.0 で 2.0 が消えると、
# 1.0 のリンクは宙に浮く。張り直されること。kickstart を失敗させ、握っている旧版が 1.0 のまま残る状況にする。
printf '#!/bin/bash\nexit 1\n' >"$T/kick.sh"
rm -f "$CRC_HOME/.last-daemon-version"; echo "$T/cask/1.0/claude" >"$CRC_HOME/.last-daemon-version"
mkdir -p "$T/cask/3.0"; : >"$T/cask/3.0/claude"; use_version 3.0; rm -rf "$T/cask/2.0"
run_watch
[ "$(readlink "$T/cask/1.0")" = "$T/cask/3.0" ] || fail "宙に浮いたリンクを張り直せていない: $(readlink "$T/cask/1.0")"
echo "ok: test_wk_version_watch"
