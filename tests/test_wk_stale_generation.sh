#!/bin/bash
# 旧世代窓判定(asid記録・世代比較・孤児記録の掃除)の回帰テスト。実環境には触れない。
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-stale-gen.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
export WK_ASID_DIR="$TMP/asid"

fail() { echo "FAIL: $*" >&2; exit 1; }

[ -z "$(wk_asid_recorded 1.wk-a)" ] || fail "未記録のはずが値あり"
[ "$(wk_generation_state 1.wk-a 200)" = unknown ] || fail "未記録はunknown"
wk_asid_record 1.wk-a 100
wk_asid_record 2.wk-b 200
[ "$(wk_asid_recorded 1.wk-a)" = 100 ] || fail "記録の読み戻し"
[ "$(wk_generation_state 1.wk-a 200)" = stale ] || fail "不一致はstale"
[ "$(wk_generation_state 2.wk-b 200)" = current ] || fail "一致はcurrent"
[ "$(wk_generation_state 2.wk-b '')" = unknown ] || fail "gui asid空はunknown"
[ "$(WK_GUI_ASID=300 wk_gui_asid)" = 300 ] || fail "WK_GUI_ASID上書き"
[ -n "$(wk_self_asid)" ] || fail "自プロセスのasid取得"
wk_asid_prune "2.wk-b"
[ ! -e "$WK_ASID_DIR/1.wk-a.asid" ] || fail "孤児記録が残った"
[ -e "$WK_ASID_DIR/2.wk-b.asid" ] || fail "生存中の記録が消えた"
echo "ok"
