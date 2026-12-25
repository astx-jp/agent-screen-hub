#!/bin/bash
# wk_reap_dead_sockets: 持ち主PIDが死んだ screen ソケットだけを消し、生存/確認不能は触らないこと。
# screen は偽物(固定の -ls 出力)、ソケットは SCREENDIR 配下に本物の unix socket を作って検証する。
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"

PFX="wk-"
LEGACY_PFX="rc-"
# unix socket のパス長上限(104)があるため短い /tmp 直下を使う(test_wk_common.sh と同じ理由)。
T="$(mktemp -d "${TMPDIR:-/tmp}/reap.XXXXXX")"
trap 'rm -rf "$T"' EXIT INT TERM
export SCREENDIR="$T/s"
mkdir -p "$SCREENDIR"

fail() { echo "FAIL: $*" >&2; exit 1; }
mksock() { (cd "$SCREENDIR" && python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "$1"); }

# 確実に死んだPIDを作る
sleep 0 & DEAD=$!; wait "$DEAD" 2>/dev/null || true
kill -0 "$DEAD" 2>/dev/null && fail "pid $DEAD is unexpectedly alive"
ALIVE=$$

ids=("$DEAD.wk-dead-1" "$DEAD.wk-other" "$ALIVE.wk-live" "1.wk-noperm" "$DEAD.rc-legacy" "$DEAD.zz-foreign")
for i in "${ids[@]}"; do mksock "$i"; done

cat > "$T/screen" <<EOS
#!/bin/bash
cat <<'L'
There are screens on:
	$DEAD.wk-dead-1	(Remote or dead)
	$DEAD.wk-other	(Dead ???)
	$ALIVE.wk-live	(Remote or dead)
	1.wk-noperm	(Remote or dead)
	$DEAD.rc-legacy	(Remote or dead)
	$DEAD.zz-foreign	(Remote or dead)
L
EOS
chmod +x "$T/screen"
SCREEN="$T/screen"

# 1) 名前指定: その名前の死んだソケットだけ消える
out=$(wk_reap_dead_sockets dead-1)
[ "$out" = "$DEAD.wk-dead-1" ] || fail "named reap output: '$out'"
[ ! -e "$SCREENDIR/$DEAD.wk-dead-1" ] || fail "dead socket not removed"
[ -e "$SCREENDIR/$DEAD.wk-other" ] || fail "other name's socket must stay with a name filter"

# 2) 全数: 死亡確認済みの wk-/rc- だけ消え、生存・確認不能・wk管理外は残る
wk_reap_dead_sockets >/dev/null
[ ! -e "$SCREENDIR/$DEAD.wk-other" ] || fail "dead wk-other not removed"
[ ! -e "$SCREENDIR/$DEAD.rc-legacy" ] || fail "dead legacy socket not removed"
[ -e "$SCREENDIR/$ALIVE.wk-live" ] || fail "socket with live owner was removed"
[ -e "$SCREENDIR/1.wk-noperm" ] || fail "unverifiable (EPERM) socket was removed"
[ -e "$SCREENDIR/$DEAD.zz-foreign" ] || fail "non-wk socket was removed"

# 3) 冪等: 2回目は何も消さず成功する
[ -z "$(wk_reap_dead_sockets)" ] || fail "second reap removed something"

# 4) 結線: 入口(spawner/new/restart)から呼ばれていること
grep -q 'wk_reap_dead_sockets' "$ROOT/bin/wk-spawner.sh" || fail "spawner does not reap"
[ "$(grep -c 'wk_reap_dead_sockets >/dev/null' "$ROOT/bin/wk")" -ge 2 ] || fail "wk new/restart do not reap"

echo "PASS: test_wk_reap_dead_sockets"
