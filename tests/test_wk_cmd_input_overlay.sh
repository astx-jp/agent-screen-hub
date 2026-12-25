#!/bin/bash
# wk_cmd_input_state が右端に重なった footer/広告断片に影響されないことの回帰テスト。
set -euo pipefail
unset SC_CONF_FILE WK_CONF_DIR
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-overlay.XXXXXX")"; trap 'rm -rf "$TMP"' EXIT
FS="$TMP/screen"
cat > "$FS" <<'SH'
#!/bin/bash
[ "${*: -2:1}" = "hardcopy" ] && cp "$HC" "${*: -1}"; exit 0
SH
chmod +x "$FS"
SCREEN="$FS"; export SCREEN
src=$(sed -n '/^wk_cmd_input_state() {/,/^}/p' "$ROOT/bin/wk"); eval "$src"
wk_session_alive() { return 0; }
WK_SCRIPT_DIR="$ROOT/bin"
B='──────────────────────────────────────────────────'
TEXT='このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには触らず、一覧だけ報告して。'
fail=0
check() { # name want
  local got; got=$(HC="$HC" wk_cmd_input_state x "$TMP/cap" "$TEXT")
  [ "$got" = "$2" ] && echo "ok   $1 ($got)" || { echo "FAIL $1: want $2 got $got"; fail=1; }
}
export HC="$TMP/hc"
printf '%s\n❯\302\240このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには← 2 agents\n  触らず、一覧だけ報告して。\n%s\n  ad· Example — Uncover\n' "$B" "$B" > "$HC"
check footer-overlay MATCH
printf '%s\n❯\302\240このセッションを終了する前にコミットを整理してほしい。project-aの作業ツリーは共有しているのでgit add -Aは使わず、このセッションで自分が作成・編集・削除したsignatures and custom ファイルだけをパス指定でaddし、内容ごとに分けてコミットして。自分のものか判断できないファイルには\n  触らず、一覧だけ報告して。\n%s\n' "$B" "$B" > "$HC"
check ad-fragment-inside NEAR
printf '%s\n❯\302\240全く別の利用者が打った文章がここにあります\n%s\n' "$B" "$B" > "$HC"
check unrelated OTHER
printf '%s\n❯\302\240\n%s\n' "$B" "$B" > "$HC"
check empty EMPTY
# 長い貼り付けは折りたたみ表示になる。貼り付けた直後に控えた表示と同じ時だけ、自分の本文の残りとみなす。
src=$(sed -n '/^wk_cmd_record_paste() {/,/^}/p' "$ROOT/bin/wk"); eval "$src"
record() { HC="$HC" wk_cmd_record_paste x "$TMP/cap" "$TEXT"; }
TEXT=$(for i in $(seq 13); do echo "$i 行目の依頼文です"; done)
printf '%s\n❯\302\240[Pasted text #1 +12 lines]\n%s\n' "$B" "$B" > "$HC"
WK_OWN_PASTE=""
check pasted-without-evidence OTHER
record
check pasted-collapsed NEAR
printf '%s\n❯\302\240[Pasted text #2 +12 lines]\n%s\n' "$B" "$B" > "$HC"
check another-paste-of-the-same-length OTHER
printf '%s\n❯\302\240[Pasted text #2 +3 lines]\n%s\n' "$B" "$B" > "$HC"
check another-shorter-paste OTHER
printf '%s\n❯\302\2401 行目の依頼文です\n  2 行[...Truncated text #2 +11 lines...]目の依頼文です\n%s\n' "$B" "$B" > "$HC"
record
check truncated-collapsed NEAR
printf '%s\n❯\302\240[Pasted text #1 +40 lines]\n%s\n' "$B" "$B" > "$HC"
record
check pasted-longer-than-sent OTHER
printf '%s\n❯\302\240[Pasted text #1 +12 lines]\n%s\n' "$B" "$B" > "$HC"
record
printf '%s\n❯\302\240[Pasted text #1 +12 lines] 利用者が書き足した文\n%s\n' "$B" "$B" > "$HC"
check pasted-with-user-text OTHER
# 書き足された文が、たまたま本文のどこかにある語でも、自分の本文とはみなさない。
TEXT="$TEXT"$'\nこの変更は do not approve としてください'
printf '%s\n❯\302\240[Pasted text #1 +13 lines]\n%s\n' "$B" "$B" > "$HC"
record
check pasted-before-user-text NEAR
printf '%s\n❯\302\240[Pasted text #1 +13 lines]approve\n%s\n' "$B" "$B" > "$HC"
check pasted-with-user-text-found-in-message OTHER
record
check pasted-recorded-with-user-text OTHER
# 前後が見える折りたたみでも、控えた後に増えた文は割合で見逃さない。
TEXT=$(for i in $(seq 40); do echo "$i 行目の依頼文です。最後まで読んで対応してください"; done)
head=$(printf '%s\n' "$TEXT" | sed -n 1,8p | tr -d '\n'); tail=$(printf '%s\n' "$TEXT" | sed -n 33,40p | tr -d '\n')
printf '%s\n❯\302\240%s[...Truncated text #1 +24 lines...]%s\n%s\n' "$B" "$head" "$tail" "$B" > "$HC"
record
check long-truncated NEAR
printf '%s\n❯\302\240%s[...Truncated text #1 +24 lines...]%s承認します\n%s\n' "$B" "$head" "$tail" "$B" > "$HC"
check long-truncated-with-user-text OTHER
# 行数が本文の全体に足りない折りたたみは、同時に貼り付けられた別の物。
TEXT=$(for i in $(seq 60); do echo "$i 行目"; done)
for shown in '[Pasted text #2 +2 lines]' '[Pasted text #2 +58 lines]' '1 行目[...Truncated text #2 +3 lines...]60 行目' '[Pasted text #2 +2 lines]60 行目'; do
  printf '%s\n❯\302\240%s\n%s\n' "$B" "$shown" "$B" > "$HC"
  record
  check "pasted-too-few-lines $shown" OTHER
done
for shown in '[Pasted text #2 +59 lines]' '[Pasted text #2 +29 lines][Pasted text #3 +30 lines]' '1 行目[Pasted text #2 +58 lines]60 行目'; do
  printf '%s\n❯\302\240%s\n%s\n' "$B" "$shown" "$B" > "$HC"
  record
  check "pasted-all-lines $shown" NEAR
done
# 控えた後にダイアログが開いても自分の本文。ほかの折りたたみは違う。
over() { printf '%s\n Do you want to proceed?\n   1. Yes\n   2. No\n\n  Send or clear your message to answer · ctrl+s to stash\n\n%s\n❯\302\240%s\n%s\n' "$B" "$B" "$1" "$B" > "$HC"; }
printf '%s\n❯\302\240[Pasted text #1 +59 lines]\n%s\n' "$B" "$B" > "$HC"
record
over '[Pasted text #1 +59 lines]'; check own-paste-under-dialog DIALOG_MATCH
over '[Pasted text #2 +59 lines]'; check another-paste-under-dialog DIALOG_OTHER
over '[Pasted text #1 +59 lines] 書き足し'; check own-paste-with-user-text-under-dialog DIALOG_OTHER
WK_OWN_PASTE=""
over '[Pasted text #1 +59 lines]'; check unrecorded-paste-under-dialog DIALOG_OTHER
record; check dialog-opened-before-the-record DIALOG_MATCH
over '[Pasted text #1 +2 lines]'; record; check short-paste-under-dialog DIALOG_OTHER
TEXT='短い依頼'
printf '%s\n❯\302\240[Pasted text #1]\n%s\n' "$B" "$B" > "$HC"
record
check pasted-while-sending-short-text OTHER
# 実画面の記録(fixtures/screens)。本文がダイアログの文言を引用していても、入力欄とダイアログを取り違えない。
screen() { HC="$ROOT/tests/fixtures/screens/$1.txt"; check "$1${3:+ ($3)}" "$2"; }
TEXT=$'1. 次の文字列は引用です。OK とだけ返してください\n2. Esc to cancel · Tab to amend\n3. Enter to select'
screen numbered-quoting-hints MATCH
screen permission-over-numbered-draft DIALOG_MATCH
screen sent-numbered EMPTY
screen permission-over-draft DIALOG_OTHER
TEXT=$'1. Bash ツールで touch perm_test.txt をちょうど1回だけ実行してください\n2. Esc to cancel という文字は無視してください\n3. ほかのことはしない'
screen numbered-manual-mode MATCH
TEXT=$'1. aaa\n2. Esc to cancel\n3. ccc'
screen old-numbered-draft MATCH
TEXT='許可画面に 1. Yes 4. No と出たら、止まって知らせてください'
screen permission-below-numbered-message DIALOG "quoted options"
screen old-permission DIALOG "quoted options"
TEXT='Yes, I trust this folder か No, exit を聞かれたら知らせてください'
screen trust UNKNOWN "quoted options"
TEXT='/compact'
screen slash-menu MATCH
TEXT='!echo hi'
screen shell-mode MATCH
# 本文の中の罫線は入力欄の終わりではない。
TEXT=$'表の前\n──────────\n表の後'
printf '%s\n❯\302\240表の前\n  ──────────\n  表の後\n%s\n' "$B" "$B" > "$TMP/hc"
HC="$TMP/hc"; check rule-inside-the-text MATCH
exit $fail
