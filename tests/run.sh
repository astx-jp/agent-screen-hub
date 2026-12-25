#!/usr/bin/env bash
# tests/test_*.py 用のテストランナー。
#
# 素の `python3` はPATH上でmacOS同梱のpython3(例: /usr/bin/python3, 3.9.6, tomllib
# 非搭載)に解決される環境があり、その場合 test_wk_codex.py 内のtomllib依存テストが
# 誤って失敗する。このランナーは bin/wk-common.sh の wk_python3() と同じ検出ロジック
# (sourceして直接呼ぶ)でtomllib搭載のpython3を選び、その上でテストを実行する。
set -euo pipefail

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# 本物の一時フォルダを掃除しない(run-all.sh と同じ。cleanup 自体のテストは自分で 1 にする)。
export WK_SCRATCH_CLEANUP=0
# 呼び出し元の sc.conf を読むと、試験用の偽の screen が本物に置き換わり得る。
unset SC_CONF_FILE WK_CONF_DIR
# shellcheck source=../bin/wk-common.sh
. "$ROOT/bin/wk-common.sh"

PY="$(wk_python3)"
echo "tests/run.sh: using $PY ($("$PY" --version 2>&1))" >&2

exec "$PY" -m unittest discover -s "$ROOT/tests" -p 'test_*.py' "$@"
