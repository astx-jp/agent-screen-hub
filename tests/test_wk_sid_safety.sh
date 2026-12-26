#!/bin/bash
# Mock-only regressions: wk must not type, stop or report success when what it sees
# on the screen (or cannot see) does not justify it. No real screen or Claude is used;
# the "server"/"claude" processes below are sleeps started and reaped by this test.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do
  # Keep only the sandbox driver's signed ps, because /bin/ps cannot run there.
  if [[ "$_v" == WK_VERIFY_PS && -n "${TMPDIR:-}" && "${WK_VERIFY_PS:-}" == "$TMPDIR/tools/ps" ]]; then
    continue
  fi
  unset "$_v"
done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-sid-safety.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
PIDS="$TMP/pids"; : > "$PIDS"
cleanup() {
  while read -r p; do kill -KILL "$p" 2>/dev/null || true; done < "$PIDS"
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM
export WK_TMP_DIR="$TMP/wk" WK_SCRATCH_ROOT="$TMP/scratch"

HOME_DIR="$TMP/home"; SID_DIR="$HOME_DIR/.local/share/wk-spawn/sid"
PROJECT="$TMP/project"; OTHER="$TMP/other"
SID=11111111-1111-4111-8111-111111111111
OTHER_SID=22222222-2222-4222-8222-222222222222
CONF="$TMP/projects.conf"
mkdir -p "$HOME_DIR/.config/sc" "$SID_DIR" "$PROJECT" "$OTHER" "$TMP/bin"
printf 'demo|%s|claude\n' "$PROJECT" > "$CONF"
printf '%s\t%s\t-\tlaunch\n' "$SID" "$PROJECT" > "$SID_DIR/demo.sid"
printf '%s\t%s\t-\tlaunch\n' "$OTHER_SID" "$OTHER" > "$SID_DIR/other.sid"
MINE="$HOME_DIR/.claude/projects/$(wk_encode_project_key "$PROJECT")"
THEIRS="$HOME_DIR/.claude/projects/$(wk_encode_project_key "$OTHER")"
mkdir -p "$MINE" "$THEIRS"
printf '{"type":"agent-name","agentName":"demo"}\n' > "$MINE/$SID.jsonl"
export TRANSCRIPT="$MINE/$SID.jsonl"
export SCREENS="$ROOT/tests/fixtures/screens"

FAKE="$TMP/fake-screen"
cat > "$FAKE" <<'SH'
#!/bin/bash
# State in $FB/: alive, id, mode, buf (composer), cur (dialog cursor). Keys are logged to $FB/keys.
D="$FB"
if [ "${1:-}" = -ls ]; then
  [ ! -e "$D/ls-fails" ] || exit 1
  if [ "$(<"$D/alive")" = 1 ]; then printf 'There is a screen on:\n\t%s\t(Detached)\n1 Socket in /tmp.\n' "$(<"$D/id")"
    [ ! -e "$D/also" ] || printf '\t%s\t(Detached)\n' "$(<"$D/also")"
  else printf 'No Sockets found in /tmp.\n'; fi
  exit 0
fi
shift 2
[ "${1:-}" != -p ] || shift 2
[ "${1:-}" = -X ] || exit 0
mode=$(<"$D/mode")
composer() { local b; b=$(<"$D/buf"); [ -z "$b" ] || [ ! -e "$D/collapsed" ] || b=$(<"$D/collapsed"); [ ! -e "$D/history" ] || [ "${2:-}" = over ] || cat "$D/history"; printf '%s\n──── demo ────\n❯\302\240%s\n────────────────\n  ? for shortcuts\n' "$1" "$b"; }
trust() { # $1=mode: the recorded screen, or the earlier wording with Yes first
  local mark1='❯' mark2=' '
  [ "$(<"$D/cur")" = 1 ] || { mark1=' '; mark2='❯'; }
  case "$1" in
    trust-old*) printf ' Quick safety check: Is this a project you created or one you trust?\n\n %s 1. Yes, I trust this folder\n   %s 2. No, exit\n\n Enter to confirm · Esc to cancel\n' "$mark1" "$mark2" ;;
    *) sed -e "s/^ ❯ No, exit/ $mark1 No, exit/" -e "s/^   Yes, I trust/ $mark2 Yes, I trust/" "$SCREENS/trust.txt" ;;
  esac
}
onboarding() { # the auto-mode question: labels as noted on 2026-08-25, layout assumed
  local m1='❯' m2=' '; [ "$(<"$D/cur")" = 1 ] || { m1=' '; m2='❯'; }
  printf '\n────────────────\n Teach auto mode about your environment?\n Takes about a minute.\n\n %s 1. Yes\n %s 2. Not now\n   3. Don\047t show again\n\n Enter to confirm · Esc to cancel\n' "$m1" "$m2"
}
HINT=' tab to amend · ctrl+x r to report unwanted prompt · esc to cancel'
dialog() { # as recorded in tests/fixtures/screens: without a cursor and above the composer while that holds text
  local i=0 label cursor
  [ ! -e "$D/history" ] || cat "$D/history"
  printf '\n────────────────\n Bash command\n touch %s\n Do you want to proceed?\n' "$(cat "$D/chosen" "$D/topic" 2>/dev/null)"
  for label in Yes 'Yes, always' No; do
    i=$((i+1)); cursor=' '
    [ "$i" != "$(<"$D/cur")" ] || [ -s "$D/buf" ] || [ "${1:-}" = partial ] || cursor='❯'
    printf ' %s %s. %s\n' "$cursor" "$i" "$label"
  done
  [ "${1:-}" != partial ] || return 0
  if [ -s "$D/buf" ]; then composer $'\n  Send or clear your message to answer · ctrl+s to stash\n' over
  else printf '\n%s\n──── demo ────\n' "$HINT"; fi
}
case "$2" in
  hardcopy)
    [ ! -e "$D/stale-after-paste" ] || [ "$(<"$D/buf")" != /exit/exit ] || exit 0
    if [ "$(<"$D/buf")" = /exit ]; then
      [ ! -e "$D/glitch-after-exit" ] || { mv "$D/glitch-after-exit" "$D/glitch"; echo x >> "$D/keys"; }
      # Another person replaces the text after it was shown once; the next capture shows theirs.
      [ ! -e "$D/swapped" ] || printf 'other text' > "$D/buf"
      [ ! -e "$D/swap-after-exit" ] || mv "$D/swap-after-exit" "$D/swapped"
    fi
    # After a key was sent: the next N captures fail, are blank, or show a half-drawn dialog.
    if [ -s "$D/keys" ] && [ -s "$D/glitch" ]; then
      read -r kind left < "$D/glitch"
      if [ "$left" -gt 0 ]; then
        echo "$kind $((left - 1))" > "$D/glitch"
        case "$kind" in
          fail) echo "No screen session found."; exit 1 ;;  # the real screen uses stdout
          blank) printf '\n\n' > "$3" ;;
          partial) dialog partial > "$3" ;;
        esac
        exit 0
      fi
    fi
    case "$mode" in
      trust) printf 'Is this a project you created or one you trust?\n ❯ Yes, I trust this folder\n  No, exit\n' ;;
      onboarding*) onboarding; [ ! -e "$D/late" ] || mv "$D/late" "$D/cur" ;;
      trust-*) trust "$mode"; [ ! -e "$D/late" ] || mv "$D/late" "$D/cur" ;;
      dialog*) dialog ;;
      listed) composer $'⏺ Next steps\n  1. Run the tests\n  2. Commit' ;;
      quoted) composer '⏺ The panel says: 1 to review · 2 to send · 0 to dismiss' ;;
      *) composer '⏺ ready' ;;
    esac > "$3" ;;
  readreg) cp "$4" "$D/reg" ;;
  paste) cat "$D/reg" >> "$D/buf"
    [ ! -e "$D/dialog-after-paste" ] || echo dialog > "$D/mode" ;;
  stuff)
    k="$3"; printf '%q\n' "$k" >> "$D/keys"
    # Text in the composer gets every key, even while a dialog is open; the dialog stays.
    case "$mode" in dialog*) [ ! -s "$D/buf" ] || mode=over-draft ;; esac
    # Otherwise arrows move the cursor, and Enter or a digit confirms at once.
    case "$mode:$k" in dialog*:[1-9]) printf '%s' "$k" > "$D/cur"; k=$'\r' ;; esac
    case "$mode:$k" in
      dialog-stuck:$'\033O'[AB]) ;;
      dialog-answered:$'\033O'[AB]) echo dialog > "$D/mode"; echo next > "$D/topic"  # by another client
        [ ! -e "$D/lands" ] || echo 2 > "$D/cur" ;;
      dialog*:$'\033OA') echo $(($(<"$D/cur") - 1)) > "$D/cur" ;;
      dialog*:$'\033OB') echo $(($(<"$D/cur") + 1)) > "$D/cur" ;;
      dialog*:$'\r') cat "$D/cur" >> "$D/chosen"; echo 1 > "$D/cur"
        case "$mode" in
          dialog-next) echo dialog > "$D/mode" ;;
          dialog-exits) echo 0 > "$D/alive"; echo 'fail 999' > "$D/glitch" ;;
          *) echo listed > "$D/mode" ;;
        esac ;;
      onboarding:[1-9]) echo "$k" >> "$D/chosen"; echo idle > "$D/mode" ;;  # a digit confirms at once
      onboarding-moves:[1-9]) echo "$k" > "$D/late" ;;  # a digit only moves the cursor, drawn late
      onboarding*:$'\r') cat "$D/cur" >> "$D/chosen"; echo idle > "$D/mode" ;;
      onboarding*) ;;
      trust-stuck:$'\033['[AB]) ;;
      trust-late:$'\033[A') echo 1 > "$D/late" ;;  # drawn only after the next capture
      trust-late:$'\033[B') echo 2 > "$D/late" ;;
      trust-*:$'\033[A') echo 1 > "$D/cur" ;;
      trust-*:$'\033[B') echo 2 > "$D/cur" ;;
      trust-*:$'\r') trust "$mode" | grep '❯' >> "$D/trusted"; echo idle > "$D/mode" ;;
      dialog*|trust*) ;;
      *:$'\r')
        if [ -e "$D/swallow-enter" ]; then rm "$D/swallow-enter"; exit 0; fi
        sent=$(<"$D/buf"); printf '%s\n' "$sent" >> "$D/sent"; : > "$D/buf"
        [ ! -e "$D/deliver" ] || SENT="$sent" python3 -c 'import json, os
print(json.dumps({"type": "user", "message": {"content": os.environ["SENT"]}}))' >> "$TRANSCRIPT"
        # Another person pastes into the composer right after the message was sent.
        if [ -e "$D/paste-after-send" ]; then
          mv "$D/paste-after-send" "$D/collapsed"; printf "someone else's text" > "$D/buf"
        fi
        [ "$sent" != /exit ] || [ -e "$D/ignore-exit" ] || echo 0 > "$D/alive"
        [ ! -e "$D/dialog-after-send" ] || echo dialog > "$D/mode" ;;
      *:$'\177'*) b=$(<"$D/buf"); left=$((${#b} - ${#k})); printf '%s' "${b:0:$((left > 0 ? left : 0))}" > "$D/buf" ;;
      *) printf '%s' "$k" >> "$D/buf" ;;
    esac ;;
  quit)
    [ ! -e "$D/quit-fails" ] || exit 1
    echo 0 > "$D/alive" ;;
esac
exit 0
SH
chmod +x "$FAKE"
printf '#!/bin/bash\nprintf "%%s\\n" "$*" > "$FB/req"\n' > "$TMP/bin/sc-req"
# Only shortens wk's waits; the processes started below use /bin/sleep.
printf '#!/bin/bash\nexec /bin/sleep 0.05\n' > "$TMP/bin/sleep"
chmod +x "$TMP/bin/sc-req" "$TMP/bin/sleep"

n=0; failures=0; case_failed=""
fail() { echo "FAIL: $*" >&2; cat "$TMP/out" >&2 2>/dev/null || true; failures=$((failures + 1)); case_failed=1; }
pass() { n=$((n + 1)); [ -n "$case_failed" ] || echo "ok $n - $*"; case_failed=""; }
reset() { # $1=mode
  export FB="$TMP/fb"; rm -rf "$FB"; mkdir -p "$FB"
  echo 1 > "$FB/alive"; echo "123.wk-demo" > "$FB/id"; echo "$1" > "$FB/mode"
  : > "$FB/buf"; : > "$FB/keys"; : > "$FB/sent"; printf 1 > "$FB/cur"
}
CLAUDE="$TMP/claude"
run() { # sets rc; output in $TMP/out
  rc=0
  HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONF" WK_SCREEN="$FAKE" WK_CLAUDE_BIN="$CLAUDE" \
    WK_CODEX_SOCKET="$TMP/none.sock" WK_HARD_KILL_TERM_WAIT=1 PATH="$TMP/bin:$PATH" \
    "$ROOT/bin/wk" "$@" > "$TMP/out" 2>&1 || rc=$?
}
alive() { kill -0 "$1" 2>/dev/null && [ "$(ps -p "$1" -o stat= | cut -c1)" != Z ]; }
# Fake screen server whose claude child ignores HUP/TERM; the server dies with $FB/alive=0.
spawn_tree() {
  FB="$FB" CLAUDE="$CLAUDE" bash -c '
    (trap "" TERM HUP; exec -a "$CLAUDE" bash -c "while :; do /bin/sleep 0.2; done" --name demo) &
    echo $! > "$FB/child"
    while [ "$(<"$FB/alive")" = 1 ]; do /bin/sleep 0.05; done' > /dev/null 2>&1 &
  server=$!; disown "$server"
  while [ ! -s "$FB/child" ]; do /bin/sleep 0.05; done
  child=$(<"$FB/child"); printf '%s\n' "$server" "$child" >> "$PIDS"
  echo "$server.wk-demo" > "$FB/id"
  for _ in $(seq 40); do [[ "$(ps -p "$child" -o command=)" == "$CLAUDE "* ]] && return 0; /bin/sleep 0.05; done
  fail "setup: fake claude did not start"
}

# killall は知らない引数で全セッションを止めない。
for arg in --help demo --dry-run; do
  reset idle; run killall "$arg"
  [ "$(<"$FB/alive")" = 1 ] && [ ! -s "$FB/keys" ] || fail "killall $arg stopped a session"
  grep -q 'usage: sc killall' "$TMP/out" || fail "killall $arg printed no usage"
done
pass "killall refuses unknown arguments"

# clear-draft は既知ダイアログに答えない。
reset trust; run clear-draft demo
[ "$rc" = 1 ] && [ ! -s "$FB/keys" ] || fail "clear-draft typed into a known dialog"
pass "clear-draft leaves a known dialog alone"

# 終了・退避: 開いているダイアログに答えず、キーを送らずに終わらせる。
for args in 'kill demo' killall 'suspend demo' 'archive --apply --no-summary demo'; do
  # trust は、入力欄ともダイアログとも見分けられない画面の例。
  for mode in dialog trust; do
    case "$args:$mode" in archive*:dialog) continue ;; esac  # archive は選択待ちのセッションを飛ばす(下で確かめる)
    reset "$mode"; spawn_tree; run $args; rm -f "$SID_DIR/demo.suspended"
    [ "$rc" = 0 ] && [ "$(<"$FB/alive")" = 0 ] || fail "$args did not end a session that shows a $mode screen"
    alive "$child" && fail "$args left claude running behind a $mode screen"
    [ ! -s "$FB/keys" ] && [ ! -s "$FB/buf" ] && [ ! -e "$FB/chosen" ] || fail "$args typed into a $mode screen: $(cat "$FB/keys")"
  done
done
reset dialog; run archive --apply --no-summary demo
[ "$(<"$FB/alive")" = 1 ] && [ ! -s "$FB/keys" ] && [ ! -s "$FB/buf" ] || fail "archive touched a session that waits for a choice"
pass "kill, killall, suspend and archive never answer an open dialog"

# kill: /exit を入れた後にダイアログが開いても Enter を送らない。
reset idle; spawn_tree; touch "$FB/dialog-after-paste"; run kill demo
[ "$rc" = 0 ] && [ "$(<"$FB/alive")" = 0 ] || fail "kill did not end the session"
[ ! -s "$FB/keys" ] && [ ! -e "$FB/chosen" ] || fail "kill pressed a key after a dialog opened: $(cat "$FB/keys")"
pass "kill sends no Enter when a dialog opens after /exit was typed"

# kill: 普段の入力欄では、今までどおり /exit で終わらせる。
reset idle; run kill demo
[ "$rc" = 0 ] && [ "$(<"$FB/sent")" = /exit ] && grep -q '^soft-killed' "$TMP/out" || fail "kill did not exit through /exit"
pass "kill sends /exit to the composer"

# フォルダの信頼の確認: 今の文言でも古い文言でも、Yes に移ったことを確かめてから答える。
for mode in trust-new trust-late trust-old trust-old-no; do
  reset "$mode"; [ "$mode" != trust-old-no ] || echo 2 > "$FB/cur"
  run cmd demo hello --wait 0
  grep -q 'Yes, I trust this folder' "$FB/trusted" 2>/dev/null || fail "$mode was not answered with Yes"
  [ "$(<"$FB/sent")" = hello ] || fail "cmd did not deliver after $mode"
done
# 画面の読み取りに一度失敗しても、読み直せれば進む。screen のエラー文を判定に混ぜない。
for n in 1 2 3; do
  reset idle; spawn_tree; echo x > "$FB/keys"; echo "fail $n" > "$FB/glitch"; run kill demo
  [ "$(cat "$FB/sent" 2>/dev/null)" = /exit ] || fail "kill gave up after $n failed captures"
done
pass "one failed capture does not stop the input check"

reset trust-stuck; run cmd demo hello --wait 0
[ "$rc" != 0 ] && [ ! -e "$FB/trusted" ] || fail "confirmed $(cat "$FB/trusted" 2>/dev/null) although the arrow key did nothing"
pass "the folder trust prompt is answered with Yes only"

# 信頼の確認の文言が会話に見えるだけの時は、下に開いている許可ダイアログや入力欄へキーを送らない。
for text in 'Trust this folder?' 'Is this a project you created or one you trust?'; do
  for mode in dialog idle; do
    reset "$mode"; printf ' %s\n\n ❯ No, exit\n   Yes, I trust this folder\n' "$text" > "$FB/history"
    run cmd demo hello --wait 0
    [ ! -e "$FB/chosen" ] && ! grep -qF '[' "$FB/keys" || fail "answered a quoted trust prompt in $mode: $(cat "$FB/keys")"
    [ "$mode" = dialog ] || [ "$(<"$FB/sent")" = hello ] || fail "cmd did not deliver below a quoted trust prompt"
  done
done
pass "a quoted trust prompt is not answered"

# --- the auto-mode question ---
for mode in onboarding onboarding-moves; do
  reset "$mode"; : > "$FB/chosen"; run cmd demo hello --wait 0
  [ "$(cat "$FB/chosen")" = 2 ] || fail "$mode was answered with [$(cat "$FB/chosen")]"
  [ "$(<"$FB/sent")" = hello ] || fail "$mode: sent [$(cat "$FB/sent")]"
done
pass "the auto-mode question is answered with Not now, and nothing else is sent"

for draft in '' 'my draft'; do
  reset idle; printf '%s' "$draft" > "$FB/buf"
  printf ' Teach auto mode about your environment?\n\n ❯ 1. Yes\n   2. Not now\n\n Enter to confirm · Esc to cancel\n' > "$FB/history"
  run cmd demo hello --wait 0
  if [ -z "$draft" ]; then [ "$(<"$FB/sent")" = hello ] || fail "sent [$(cat "$FB/sent")] below a quoted question"
  else [ ! -s "$FB/sent" ] && [ "$(<"$FB/buf")" = "$draft" ] || fail "draft: sent [$(cat "$FB/sent")], left [$(cat "$FB/buf")]"; fi
done
pass "a quoted auto-mode question is not answered"

# 強制終了に回る試験は、実在する他のプロセスに届かないよう spawn_tree の番号を使う。
reset idle; spawn_tree; printf 'my draft' > "$FB/buf"; run kill demo
[ ! -s "$FB/sent" ] || fail "kill sent [$(cat "$FB/sent")]"
[ "$(<"$FB/alive")" = 0 ] || fail "kill left a session with a draft running"
pass "kill does not send a draft"

# 確かめた後に別の人が入力欄を書き換えても、その文を送らない。
reset idle; spawn_tree; echo 1 > "$FB/swap-after-exit"; run kill demo
! grep -q 'other text' "$FB/sent" || fail "kill sent [$(cat "$FB/sent")]"
pass "kill sends Enter on the screen it checked"

reset idle; spawn_tree; echo 'fail 1' > "$FB/glitch-after-exit"; run kill demo
[ "$(cat "$FB/sent")" = /exit ] || fail "one failed capture after /exit: sent [$(cat "$FB/sent")]"
pass "one failed capture after /exit does not end in a hard kill"

# 読み取りが成功を返しても画面を書き出さない時に、前の画面の /exit を今の画面と読まない。
reset idle; spawn_tree; printf /exit > "$FB/buf"; touch "$FB/stale-after-paste"; run kill demo
[ ! -s "$FB/sent" ] || fail "kill trusted a stale capture and sent [$(cat "$FB/sent")]"
pass "kill does not read an old capture as the current screen"

# select: 矢印キーが効かなかった時、既定の選択肢を Enter で確定しない。
reset dialog-stuck; run select demo 3
[ "$rc" = 1 ] && [ ! -e "$FB/chosen" ] || fail "select confirmed option $(cat "$FB/chosen" 2>/dev/null) instead of 3"
reset dialog; run select demo 3
[ "$rc" = 0 ] && [ "$(<"$FB/chosen")" = 3 ] || fail "select did not confirm option 3"
pass "select presses Enter only on the requested option"

# select: 画面を読めなかった・描き直し途中だった時を、閉じたと読まない。
for kind in fail blank partial; do
  reset dialog; echo "$kind 2" > "$FB/glitch"; run select demo 3
  [ "$rc" = 0 ] && [ -e "$FB/chosen" ] && [ "$(<"$FB/chosen")" = 3 ] || fail "select did not confirm option 3 after a transient $kind capture"
  reset dialog; echo "$kind 999" > "$FB/glitch"; run select demo 3
  [ "$rc" = 1 ] && ! grep -q '^selected' "$TMP/out" || fail "select reported success without a readable screen ($kind)"
done
pass "select does not read an unreadable screen as a closed dialog"

# select: 選択で窓ごと終わった時は成功。
reset dialog-exits; run select demo 2
[ "$rc" = 0 ] && [ "$(<"$FB/chosen")" = 2 ] || fail "select mishandled an option that ends the session"
pass "select accepts an option that ends the session"

# select: 番号で始まる送信済みの本文が上に見えていても、2番以降を選べる。
for target in 1 2 3; do
  reset dialog; printf '❯ 1. run the tests\n  2. Esc to cancel\n  9. commit the result\n' > "$FB/history"; run select demo "$target"
  [ "$rc" = 0 ] && [ "$(<"$FB/chosen")" = "$target" ] || fail "select did not confirm option $target below a numbered message"
done
run select demo 9
[ "$rc" = 1 ] || fail "select took a numbered line of the conversation for a dialog"
pass "select ignores a numbered message above the dialog"

# select: 続けて次の許可が開いても、確定は頼まれた1回だけ。
for target in 1 2; do
  reset dialog-next; run select demo "$target"
  [ "$rc" = 0 ] && [ "$(<"$FB/chosen")" = "$target" ] || fail "select answered the next dialog too: $(tr '\n' ' ' < "$FB/chosen")"
  grep -q '続けて別の選択ダイアログ' "$TMP/out" || fail "select did not report the next dialog"
done
pass "select answers one dialog only"

# select: 移動の途中でほかの端末が答え、次の許可に変わったら、以後のキーを送らない。
for start in 1 2; do  # 次のダイアログの選択位置が元と同じ時と、目的の番号と同じ時
  reset dialog-answered; echo 1 > "$FB/cur"; [ "$start" = 1 ] || touch "$FB/lands"
  run select demo 2
  [ "$rc" = 1 ] && [ ! -e "$FB/chosen" ] && [ "$(wc -l < "$FB/keys")" -eq 1 ] || fail "select kept typing into another dialog ($start)"
  ! grep -q '^selected' "$TMP/out" || fail "select reported success for another dialog"
done
pass "select stops when another dialog replaces the one it was asked about"

# select / clear-draft / cmd: 下書きの上に開いたダイアログには何も送らない。キーは下書きに入り、Esc はダイアログを断る。
for command in 'select demo 2' 'clear-draft demo' 'cmd demo hello --wait 0' 'cmd demo hello --force --wait 0'; do
  reset dialog; printf '1. their draft' > "$FB/buf"
  # shellcheck disable=SC2086
  run $command
  [ "$rc" = 1 ] && [ ! -s "$FB/keys" ] && [ "$(<"$FB/buf")" = '1. their draft' ] || fail "$command typed into a dialog over a draft"
done
pass "a dialog over somebody's draft is left alone"

# cmd: 折りたたまれた自分の本文の上にダイアログが開いたら、本文を消し、sc select で答えられるようにする。
reset idle; touch "$FB/dialog-after-paste"; echo '[Pasted text #1 +2 lines]' > "$FB/collapsed"
run cmd demo $'first line\nsecond line\nthird line' --wait 0
[ "$rc" = 1 ] && [ ! -s "$FB/buf" ] && [ ! -s "$FB/sent" ] && [ ! -e "$FB/chosen" ] || fail "cmd left its collapsed text over the dialog"
run select demo 2
[ "$rc" = 0 ] && [ "$(<"$FB/chosen")" = 2 ] || fail "select could not answer after cmd cleaned up"
reset idle; touch "$FB/dialog-after-paste"; echo '[Pasted text #1 +1 lines]' > "$FB/collapsed"
run cmd demo $'first line\nsecond line\nthird line' --wait 0
[ "$rc" = 1 ] && [ -s "$FB/buf" ] || fail "cmd erased a collapsed text that is not its own"
pass "cmd takes back its own collapsed text when a dialog opens"

# 会話本文にあるパネル文言で /exit を壊さない。
reset quoted; run kill demo
[ "$(<"$FB/sent")" = /exit ] || fail "quoted panel text corrupted /exit: $(<"$FB/sent")"
grep -q 'soft-killed' "$TMP/out" || fail "session was not soft-killed"
pass "quoted feedback panel text does not corrupt /exit"

# screen -ls が失敗しただけで「終了した」と報告しない。
reset idle
/bin/sleep 300 & server=$!; disown "$server"; echo "$server" >> "$PIDS"
echo "$server.wk-demo" > "$FB/id"
(
  SCREEN="$FAKE"
  eval "$(sed -n -e '/^wk_session_alive()/,/^}/p' -e '/^wk_pid_alive()/,/^}/p' "$ROOT/bin/sc")"
  wk_session_alive "$server.wk-demo" || exit 1
  touch "$FB/ls-fails"
  wk_session_alive "$server.wk-demo" || exit 2
  rm "$FB/ls-fails"; echo 0 > "$FB/alive"
  ! wk_session_alive "$server.wk-demo" || exit 3
) || fail "wk_session_alive misread the listing (case $?)"
pass "a failed screen listing is not read as a stopped session"

# cmd: 送信後に許可ダイアログが開いたら、再送の Enter で確定しない。
reset idle; touch "$FB/dialog-after-send"; run cmd demo 'please run the tests now' --wait 0
[ "$(<"$FB/sent")" = 'please run the tests now' ] || fail "setup: message was not sent"
[ ! -e "$FB/chosen" ] || fail "Enter retry approved a permission dialog"
reset idle; touch "$FB/dialog-after-send" "$FB/deliver"; run cmd demo '1. run the tests' --wait 0
[ "$rc" = 0 ] && [ ! -e "$FB/chosen" ] || fail "a delivered message was reported as unsent because it opened a dialog"
pass "cmd does not press Enter on a dialog opened after sending"

# cmd: 長文が折りたたみ表示でも、取りこぼされた Enter を再送して送信し切る。
reset idle; touch "$FB/swallow-enter"; printf '[Pasted text #1 +12 lines]' > "$FB/collapsed"
long=$(for i in $(seq 13); do echo "line $i of the long instruction"; done)
run cmd demo "$long" --wait 0
[ "$(<"$FB/sent")" = "$long" ] || fail "a collapsed paste was left unsent after a swallowed Enter"
[ ! -s "$FB/buf" ] || fail "the collapsed paste is still in the composer"
pass "cmd retries Enter while its own paste is shown collapsed"

# cmd: 送信後に利用者が貼り付けた別の長文は、送信も消去もしない。会話に届いた後も同じ。
for delivered in no yes; do
  reset idle; printf '[Pasted text #1 +12 lines]' > "$FB/collapsed"
  printf '[Pasted text #2 +12 lines]' > "$FB/paste-after-send"
  [ "$delivered" = no ] || touch "$FB/deliver"
  run cmd demo "$long" --wait 0
  [ "$(<"$FB/sent")" = "$long" ] || fail "another person's paste was submitted (delivered=$delivered)"
  [ "$(<"$FB/buf")" = "someone else's text" ] || fail "another person's paste was erased (delivered=$delivered)"
done
head -n 1 "$MINE/$SID.jsonl" > "$TMP/first"; mv "$TMP/first" "$MINE/$SID.jsonl"
pass "cmd leaves another person's collapsed paste alone"

# cmd: 別名のセッションの会話にある同文を送達の証拠にしない。
reset idle
printf '{"type":"user","message":{"content":"summarize this conversation"}}\n{"type":"assistant","message":{"role":"assistant","content":"ANSWER OF OTHER"}}\n' > "$THEIRS/$OTHER_SID.jsonl"
run cmd demo 'summarize this conversation' --wait 0
grep -q 'sent+delivered' "$TMP/out" && fail "delivery was confirmed from another session's transcript"
[ "$rc" = 1 ] || fail "unconfirmed delivery exited $rc"
rm "$THEIRS/$OTHER_SID.jsonl"
pass "cmd does not take another session's transcript as its own"

# cmd: 番号で始まる本文でも、取りこぼされた Enter を再送して送信し切る。
for text in '1. run the tests 2. commit the result' $'1. run the tests\n2. commit the result'; do
  reset idle; touch "$FB/swallow-enter" "$FB/deliver"; run cmd demo "$text" --wait 0
  [ "$rc" = 0 ] && [ "$(<"$FB/sent")" = "$text" ] && [ ! -s "$FB/buf" ] || fail "numbered text was left unsent after a swallowed Enter"
done
pass "cmd retries Enter for text that starts with a number"

# cmd: 操作案内を引用する番号付きの本文も送り切る。
for enter in '' swallow; do
  reset idle; touch "$FB/deliver"; [ -z "$enter" ] || touch "$FB/swallow-enter"
  text=$'1. 許可画面が出たら Yes を押さない\n2. Esc to cancel と出ていたら知らせる\n3. Enter to select'
  run cmd demo "$text" --wait 0
  [ "$rc" = 0 ] && [ "$(<"$FB/sent")" = "$text" ] && [ ! -s "$FB/buf" ] || fail "numbered text that quotes a dialog hint was not sent"
done
pass "cmd sends numbered text that quotes a dialog hint"

# cmd: 開いた選択ダイアログは、番号で始まる本文を送った後でも確定しない。
reset idle; touch "$FB/dialog-after-send"; run cmd demo '1. run the tests 2. commit the result' --wait 0
[ "$rc" = 1 ] && [ "$(<"$FB/sent")" = '1. run the tests 2. commit the result' ] || fail "setup: numbered text was not sent"
[ ! -e "$FB/chosen" ] || fail "Enter retry approved a dialog"
pass "cmd does not press Enter on a dialog after numbered text"

# cmd: 本文が選択肢を引用していても、開いたダイアログへ Enter も消去も送らない。
quoting='if you see 1. Yes 2. Yes, always 3. No then stop and tell me'
reset idle; touch "$FB/dialog-after-send"; run cmd demo "$quoting" --wait 0
[ "$rc" = 1 ] && [ "$(<"$FB/sent")" = "$quoting" ] || fail "setup: quoting text was not sent"
[ ! -e "$FB/chosen" ] || fail "Enter retry approved a dialog quoted by the message"
! grep -q 177 "$FB/keys" || fail "erase keys were sent to a dialog quoted by the message"
pass "cmd leaves a dialog alone when the message quotes its options"

# cmd: 本文を入れた直後にダイアログが開いたら、Enter を送らず、自分の本文だけを消す(残すと答えが本文に入る)。
for text in 'please run the tests now' "$quoting" $'1. run the tests\n2. Esc to cancel'; do
  reset idle; touch "$FB/dialog-after-paste"; run cmd demo "$text" --wait 0
  [ "$rc" = 1 ] && [ ! -e "$FB/chosen" ] && [ ! -s "$FB/sent" ] && ! grep -qv 177 "$FB/keys" || fail "a dialog opened after the paste was answered"
  [ ! -s "$FB/buf" ] && [ "$(<"$FB/mode")" = dialog ] || fail "the unsent message still covers the dialog"
  grep -q '未送信' "$TMP/out" || fail "the unsent message was not reported"
done
pass "cmd does not press Enter on a dialog opened after the paste"

# cmd: この窓が /resume などで開いた会話は、別名の古い台帳に残っていても送達の証拠にする。
shared=33333333-3333-4333-8333-333333333333
printf '%s\t%s\t-\tlaunch\n' "$shared" "$PROJECT" > "$SID_DIR/old.sid"
state="$HOME_DIR/.local/share/wk-spawn/status/demo/state.json"; mkdir -p "${state%/*}"
printf '#!/bin/bash\ncase "$*" in "-ww -p 123 -o command=") echo "SCREEN -dmS wk-demo bash -lc cd x && exec env A=b WK_LAUNCH_ID=1-2-3 claude" ;; *) exec "%s" "$@" ;; esac\n' "${WK_VERIFY_PS:-/bin/ps}" > "$TMP/launch-ps"
chmod +x "$TMP/launch-ps"
deliver_shared() { # $1=この窓の状態 hook の launch_id $2=old の窓も動いているか
  reset idle; touch "$FB/deliver"; [ "$2" = no ] || echo "124.wk-old" > "$FB/also"
  printf '{"type":"agent-name","agentName":"old"}\n' > "$MINE/$shared.jsonl"
  printf '{"launch_id":"%s","session_id":"%s"}\n' "$1" "$shared" > "$state"
  TRANSCRIPT="$MINE/$shared.jsonl" WK_VERIFY_PS="$TMP/launch-ps" run cmd demo 'please deploy it now' --wait 0
}
deliver_shared none no
[ "$rc" = 0 ] || fail "delivery to a stopped name's conversation was not confirmed"
deliver_shared 1-2-3 yes
[ "$rc" = 0 ] || fail "delivery to the conversation this window has open was not confirmed"
mv "$SID_DIR/demo.sid" "$TMP/demo.sid"; deliver_shared 1-2-3 yes; mv "$TMP/demo.sid" "$SID_DIR/demo.sid"
[ "$rc" = 0 ] || fail "delivery in a window without a ledger entry was not confirmed"
deliver_shared none yes
[ "$rc" = 1 ] || fail "a running session's conversation was taken as this window's"
rm "$SID_DIR/old.sid" "$MINE/$shared.jsonl" "$state"
pass "cmd confirms delivery in a conversation another name's ledger still lists"

# restart: 残った claude を止めてから、同じ会話を再開する。
reset idle; spawn_tree; run restart demo
[ "$rc" = 0 ] && grep -q -- "--resume $SID" "$FB/req" || fail "restart did not resume"
alive "$child" && fail "restart resumed while the old claude was still running"
pass "restart stops a surviving claude before resuming"

# restart: 窓が閉じなければ再開を依頼しない。
reset idle; spawn_tree; touch "$FB/quit-fails"; run restart demo
[ "$rc" = 1 ] && [ ! -e "$FB/req" ] || fail "restart continued although the old window is still open"
echo 0 > "$FB/alive"
pass "restart aborts when the old window stays open"

# restart: ps が使えず claude の有無を確かめられない時は、何も止めない。
reset idle; spawn_tree; WK_VERIFY_PS=/usr/bin/false run restart demo
[ "$rc" = 1 ] && [ ! -e "$FB/req" ] || fail "restart continued without knowing whether claude is running"
alive "$child" && [ "$(<"$FB/alive")" = 1 ] || fail "restart stopped the session although ps failed"
echo 0 > "$FB/alive"; kill -KILL "$child" 2>/dev/null
pass "restart stops nothing when ps fails"

# archive: 強制終了に回った時も claude を孤児として残さない。
reset idle; spawn_tree
touch "$FB/ignore-exit"; run archive --apply --no-summary demo
[ "$rc" = 0 ] && grep -q '^ARCHIVED demo' "$TMP/out" || fail "archive did not finish"
alive "$child" && fail "archive left the claude process running"
pass "archive stops a claude that survives the screen"

[ "$failures" -eq 0 ] || { echo "FAILED: $failures" >&2; exit 1; }
echo "PASS: test_wk_sid_safety"
