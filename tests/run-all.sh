#!/usr/bin/env bash
# tests/test_wk_*.sh と test_*.py をまとめて実行し、失敗したテストを最後に一覧する。
#   tests/run-all.sh            全部実行
#   tests/run-all.sh <部分文字列>  ファイル名に部分文字列を含む .sh と、(.py は -k で) 絞り込む
# .py は run.sh(tomllib 搭載 python3 を選ぶ)経由で実行する。.sh は1本ごとに独立して実行し、
# 失敗しても続行する。1本でも失敗すれば終了コード 1。
set -uo pipefail

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# wk new / wk archive が本物の一時フォルダ(/private/tmp/claude-<uid>)を掃除しないようにする。
# cleanup 自体のテスト(test_wk_scratch*)は自分で WK_SCRATCH_CLEANUP=1 にして動かす。
export WK_SCRATCH_CLEANUP=0
# 呼び出し元の sc.conf を読むと、試験用の偽の screen が本物に置き換わり得る。
unset SC_CONF_FILE WK_CONF_DIR
filter="${1:-}"
failed=()

run() { # $1=label, rest=command
  local label="$1"; shift
  echo "=== $label" >&2
  if "$@" >"${TMPDIR:-/tmp}/run-all.$$.log" 2>&1; then
    echo "ok   $label" >&2
  else
    echo "FAIL $label" >&2
    tail -n 20 "${TMPDIR:-/tmp}/run-all.$$.log" >&2
    failed+=("$label")
  fi
  rm -f "${TMPDIR:-/tmp}/run-all.$$.log"
}

for f in "$ROOT"/tests/test_wk_*.sh; do
  case "$f" in *"$filter"*) run "$(basename "$f")" bash "$f" ;; esac
done

if [ -z "$filter" ]; then
  run "test_*.py (run.sh)" bash "$ROOT/tests/run.sh"
else
  run "test_*.py -k $filter (run.sh)" bash "$ROOT/tests/run.sh" -k "$filter"
fi

if [ "${#failed[@]}" -gt 0 ]; then
  echo "--- 失敗 ${#failed[@]} 件:" >&2
  printf '  %s\n' "${failed[@]}" >&2
  exit 1
fi
echo "--- 全て成功" >&2
