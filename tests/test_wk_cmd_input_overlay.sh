#!/bin/bash
# wk_cmd_input_state が右端に重なった footer/広告断片に影響されないことの回帰テスト。
set -euo pipefail
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
FS="$TMP/screen"
cat > "$FS" <<'SH'
#!/bin/bash
[ "${*: -2:1}" = "hardcopy" ] && cp "$HC" "${*: -1}"; exit 0
SH
chmod +x "$FS"
SCREEN="$FS"; export SCREEN
src=$(sed -n '/^wk_cmd_input_state() {/,/^}/p' "$ROOT/bin/wk"); eval "$src"
wk_session_alive() { return 0; }
B='──────────────────────────────────────────────────'
TEXT='このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには触らず、一覧だけ報告して。'
fail=0
check() { # name want
  local got; got=$(HC="$HC" wk_cmd_input_state x "$TMP/cap" "$TEXT")
  [ "$got" = "$2" ] && echo "ok   $1 ($got)" || { echo "FAIL $1: want $2 got $got"; fail=1; }
}
export HC="$TMP/hc"
printf '%s\n❯ このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには← 2 agents\n  触らず、一覧だけ報告して。\n%s\n  ad· Example — Uncover\n' "$B" "$B" > "$HC"
check footer-overlay MATCH
printf '%s\n❯ このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したsignatures and custom ファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには\n  触らず、一覧だけ報告して。\n%s\n' "$B" "$B" > "$HC"
check ad-fragment-inside NEAR
printf '%s\n❯ 全く別の利用者が打った文章がここにあります\n%s\n' "$B" "$B" > "$HC"
check unrelated OTHER
printf '%s\n❯ \n%s\n' "$B" "$B" > "$HC"
check empty EMPTY
exit $fail
