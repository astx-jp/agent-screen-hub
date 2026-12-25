#!/bin/bash
# Mock-only: all seven ledger entries, deterministic failures, and screen name.
# GNU timeout, permission failures, real screen and real sessions are not used.
set -euo pipefail

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-rename.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
PYTHON=$(command -v python3)
REAL_MV=/bin/mv
HOME_DIR="$TMP/home"
BASE="$HOME_DIR/.local/share/wk-spawn"
MOCK="$TMP/mock"
LOG="$TMP/screen.log"
NAMEF="$TMP/name"
MVLOG="$TMP/mv.log"
OUT="$TMP/output"
EXPECTED="$TMP/expected"
mkdir -p "$MOCK"
# Keep the selected interpreter on the restricted PATH used by env -i.
ln -s "$PYTHON" "$MOCK/python3"
old_paths=(sid/old.sid sid/old.suspended sid/old.dirs status/old launch/old asid/123.wk-old.asid auto/old.auto codex/old.json gemini/old.json)
new_paths=(sid/new.sid sid/new.suspended sid/new.dirs status/new launch/new asid/123.wk-new.asid auto/new.auto codex/new.json gemini/new.json)

cat > "$MOCK/screen" <<'SH'
#!/bin/bash
set -eu
if [ "$#" -eq 1 ] && [ "$1" = -ls ]; then
  # First list after -X still reports the old name; subsequent lists see new.
  if [ -f "$FAKE_NAME.pending" ]; then
    if [ -f "$FAKE_NAME.seen" ]; then
      /bin/mv "$FAKE_NAME.pending" "$FAKE_NAME"
      rm "$FAKE_NAME.seen"
    else
      : > "$FAKE_NAME.seen"
    fi
  fi
  printf 'There is a screen on:\n\t123.%s\t(Detached)\n1 Socket in /tmp.\n' "$(<"$FAKE_NAME")"
  exit 0
fi
printf '%s\n' "$*" >> "$FAKE_LOG"
if [ "$#" -ne 5 ] || [ "$1" != -S ] || [ "$3" != -X ] || [ "$4" != sessionname ]; then
  exit 97
fi
[ "$2" = "123.$(<"$FAKE_NAME")" ] || exit 97
case "$5:$FAKE_SCREEN_MODE" in
  wk-new:error) exit 17 ;;
  wk-new:noop) exit 0 ;;
  wk-new:delay) printf '%s\n' "$5" > "$FAKE_NAME.pending"; exit 0 ;;
  wk-new:after|wk-new:rollback-error)
    printf '%s\n' "$5" > "$FAKE_NAME"
    exit 17 ;;
  wk-old:rollback-error) exit 17 ;;
esac
printf '%s\n' "$5" > "$FAKE_NAME"
SH

cat > "$MOCK/mv" <<'SH'
#!/bin/bash
set -eu
# Refuse to touch anything outside the fixture, even if the caller is broken.
[ "$#" -eq 3 ] && [ "$1" = -n ] || exit 97
case "$2" in "$FAKE_BASE"/*) ;; *) exit 97 ;; esac
case "$3" in "$FAKE_BASE"/*) ;; *) exit 97 ;; esac
src=${2#"$FAKE_BASE/"}; dst=${3#"$FAKE_BASE/"}
printf '%s -> %s\n' "$src" "$dst" >> "$FAKE_MV_LOG"
if [ "$src" = "$FAKE_FAIL_SRC" ]; then
  printf 'injected forward failure: %s\n' "$src" >> "$FAKE_MV_LOG"
  case "$FAKE_MV_MODE" in
    noop) exit 0 ;;
    after) /bin/mv "$@"; exit 17 ;;
    after-conflict) /bin/mv "$@"; printf 'recreated by hook\n' > "$2"; exit 17 ;;
    conflict) printf 'recreated by hook\n' > "$FAKE_BASE/sid/old.sid" ;;
  esac
  exit 17
fi
if [ "$src" = "$FAKE_ROLLBACK_FAIL_SRC" ]; then
  printf 'injected rollback failure: %s\n' "$src" >> "$FAKE_MV_LOG"
  exit 17
fi
exec /bin/mv "$@"
SH
chmod +x "$MOCK/screen" "$MOCK/mv"

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$1" >&2
  [ ! -f "$OUT" ] || cat "$OUT" >&2
  exit 1
}

setup() {
  rm -rf "$HOME_DIR" "$EXPECTED"
  mkdir -p "$HOME_DIR/.config/wk" "$BASE/sid" "$BASE/status/old" \
    "$BASE/launch/old" "$BASE/asid" "$BASE/auto" "$BASE/codex" "$BASE/gemini"
  : > "$BASE/admission.lock"
  # Give every path distinctive content, including directory contents.
  printf 'sid-1\t%s\t-\n' "$HOME_DIR/absent-project" > "$BASE/sid/old.sid"
  printf 'suspended\n' > "$BASE/sid/old.suspended"
  printf '/added\0' > "$BASE/sid/old.dirs"
  printf '{"phase":"idle"}\n' > "$BASE/status/old/state.json"
  printf 'launch log\n' > "$BASE/launch/old/launch.log"
  printf 'asid-1\n' > "$BASE/asid/123.wk-old.asid"
  printf '/worktree\n' > "$BASE/auto/old.auto"
  printf '{"codex":"old"}\n' > "$BASE/codex/old.json"
  printf '{"gemini":"old"}\n' > "$BASE/gemini/old.json"
  # Exercise the real rename branch only. The best-effort recursive `wk cmd`
  # will refuse a deliberately absent project before any capture/input/probe.
  printf 'new|%s\n' "$HOME_DIR/absent-project" > "$HOME_DIR/.config/wk/projects.conf"
  rm -f "$NAMEF.pending" "$NAMEF.seen"
  printf 'wk-old\n' > "$NAMEF"
  : > "$LOG"; : > "$MVLOG"; : > "$OUT"
  fail_src=""; rollback_fail_src=""; mv_mode=error; screen_mode=ok
}

snapshot() { cp -RP "$BASE" "$EXPECTED"; }

wk() {
  # env -i drops inherited WK_*, SID_DIR, BASH_ENV, STY and user config.
  # Python is already a wk dependency. Kill the test process group on timeout
  # without requiring GNU coreutils (also works with macOS Bash 3.2).
  env -i HOME="$HOME_DIR" PATH="$MOCK:/usr/bin:/bin" LC_ALL=C \
    TMPDIR="$TMP" WK_SCREEN="$MOCK/screen" WK_CONF_DIR="$HOME_DIR/.config/wk" \
    WK_PROJECTS_CONF="$HOME_DIR/.config/wk/projects.conf" \
    WK_SKIP_CODEX=1 WK_SKIP_GEMINI=1 WK_SCRATCH_CLEANUP=0 \
    FAKE_BASE="$BASE" FAKE_LOG="$LOG" FAKE_NAME="$NAMEF" FAKE_MV_LOG="$MVLOG" \
    FAKE_FAIL_SRC="$fail_src" FAKE_MV_MODE="$mv_mode" \
    FAKE_ROLLBACK_FAIL_SRC="$rollback_fail_src" FAKE_SCREEN_MODE="$screen_mode" \
    "$PYTHON" - "$ROOT/bin/wk" "$@" <<'PY'
import os
import signal
import subprocess
import sys

p = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, start_new_session=True)
try:
    rc = p.wait(timeout=20)
except subprocess.TimeoutExpired:
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    sys.exit(124)
sys.exit(rc if rc >= 0 else 128 - rc)
PY
}

expect_rc() {
  local want="$1" rc=0; shift
  wk rename old "$@" > "$OUT" 2>&1 || rc=$?
  [ "$rc" -eq "$want" ] || fail "exit code $rc, expected $want"
}

expect_tree() { diff -r "$EXPECTED" "$BASE" || fail "ledger differs"; }
expect_name() { [ "$(<"$NAMEF")" = "$1" ] || fail "screen name differs"; }
expect_no_screen_change() { expect_name wk-old; [ ! -s "$LOG" ] || fail "unexpected screen command"; }
expect_no_mv() { [ ! -s "$MVLOG" ] || fail "unexpected mv"; }
expect_no_conversation() {
  if grep -Fq '/rename が会話に届いたかは確認できませんでした' "$OUT"; then
    fail "conversation command reached after failure"
  fi
}
expect_forward_failure() {
  grep -Fxq "injected forward failure: $fail_src" "$MVLOG" || fail "fault not reached"
}
expect_new_tree() {
  local i
  for ((i=0; i<${#old_paths[@]}; i++)); do
    if [ -e "$EXPECTED/${old_paths[$i]}" ]; then
      "$REAL_MV" "$EXPECTED/${old_paths[$i]}" "$EXPECTED/${new_paths[$i]}"
    fi
  done
  expect_tree
}

invalid() {
  snapshot; expect_rc 1 'a b'; expect_tree; expect_no_screen_change; expect_no_mv
}
collision() {
  case "$1" in
    launch) mkdir -p "$BASE/launch/new" ;;
    asid) printf 'existing target\n' > "$BASE/asid/123.wk-new.asid" ;;
    symlink) ln -s "$TMP/absent" "$BASE/sid/new.sid" ;;
  esac
  snapshot; expect_rc 2 new; expect_no_screen_change; expect_no_mv
  if [ "$1" = symlink ]; then
    [ -L "$BASE/sid/new.sid" ] && [ "$(readlink "$BASE/sid/new.sid")" = "$TMP/absent" ] || fail "symlink changed"
    # diff -r may follow dangling links. Check the link itself, then compare the rest.
    rm "$BASE/sid/new.sid" "$EXPECTED/sid/new.sid"
  fi
  expect_tree
}
locked() {
  mkdir -p "$BASE/sid/.locks/old.lock"
  snapshot; expect_rc 2 new; expect_tree; expect_no_screen_change; expect_no_mv
}
admission_collision() {
  printf '%s\n' '{"new":{"agent":"claude","depth":1,"parent":"","root":"new"}}' > "$BASE/tree.json"
  snapshot; expect_rc 2 new; expect_tree; expect_no_screen_change; expect_no_mv
  grep -Fq 'REFUSED: admission ledger' "$OUT" || fail "admission collision not reported"
}
move_failure() {
  fail_src="$1"; mv_mode="${2:-error}"
  snapshot; expect_rc 1 new; expect_forward_failure
  expect_tree; expect_no_screen_change; expect_no_conversation
}
forward_conflict() {
  fail_src=gemini/old.json; mv_mode=after-conflict
  snapshot; expect_rc 1 new; expect_forward_failure
  "$REAL_MV" "$EXPECTED/gemini/old.json" "$EXPECTED/gemini/new.json"
  printf 'recreated by hook\n' > "$EXPECTED/gemini/old.json"
  expect_tree; expect_no_screen_change; expect_no_conversation
  grep -Fq '移動後の状態を確定できません' "$OUT" || fail "ambiguous move not reported"
  grep -Fq 'ロールバックが不完全' "$OUT" || fail "incomplete rollback not reported"
}
screen_failure() {
  screen_mode="$1"
  printf '%s\n' '{"old":{"agent":"claude","depth":1,"parent":"","root":"old"}}' > "$BASE/tree.json"
  snapshot; expect_rc 1 new; expect_tree; expect_name wk-old; expect_no_conversation
  grep -Fxq -- '-S 123.wk-old -X sessionname wk-new' "$LOG" || fail "screen fault not reached"
  if [ "$screen_mode" = after ]; then
    grep -Fxq -- '-S 123.wk-new -X sessionname wk-old' "$LOG" || fail "screen rollback not attempted"
  fi
}
rollback_failure() {
  fail_src=gemini/old.json; rollback_fail_src=status/new
  snapshot; expect_rc 1 new; expect_forward_failure
  grep -Fxq 'injected rollback failure: status/new' "$MVLOG" || fail "rollback fault not reached"
  "$REAL_MV" "$EXPECTED/status/old" "$EXPECTED/status/new"
  expect_tree; expect_no_screen_change; expect_no_conversation
  grep -Fq 'rollback failed:' "$OUT" || fail "rollback failure not reported"
  grep -Fq "$BASE/status/new -> $BASE/status/old" "$OUT" || fail "unrestored pair not reported"
}
rollback_conflict() {
  fail_src=gemini/old.json; mv_mode=conflict
  snapshot; expect_rc 1 new; expect_forward_failure
  "$REAL_MV" "$EXPECTED/sid/old.sid" "$EXPECTED/sid/new.sid"
  printf 'recreated by hook\n' > "$EXPECTED/sid/old.sid"
  expect_tree; expect_no_screen_change; expect_no_conversation
  grep -Fq 'rollback failed:' "$OUT" || fail "rollback conflict not reported"
}
screen_rollback_failure() {
  screen_mode=rollback-error
  printf '%s\n' '{"old":{"agent":"claude","depth":1,"parent":"","root":"old"}}' > "$BASE/tree.json"
  snapshot; expect_rc 1 new
  printf '%s' '{"new": {"agent": "claude", "depth": 1, "parent": "", "root": "old"}}' > "$EXPECTED/tree.json"
  expect_new_tree; expect_name wk-new; expect_no_conversation
  grep -Fxq -- '-S 123.wk-new -X sessionname wk-old' "$LOG" || fail "screen rollback not attempted"
  grep -Fq 'screen 名を復元できませんでした' "$OUT" || fail "screen rollback failure not reported"
}
success() {
  if [ "$1" = delay ]; then screen_mode=delay; fi
  if [ "$1" = empty ]; then
    local i
    for i in "${old_paths[@]}"; do rm -rf "$BASE/$i"; done
  fi
  snapshot; expect_rc 0 new; expect_new_tree; expect_name wk-new
  [ "$(<"$LOG")" = '-S 123.wk-old -X sessionname wk-new' ] || fail "unexpected screen commands"
  grep -Fq "dir not found for 'new'" "$OUT" || fail "cmd did not resolve new screen name"
  grep -Fq '/rename が会話に届いたかは確認できませんでした' "$OUT" || fail "best-effort cmd failure not reported"
}

# Optional exact case name for independent red/green checks.
filter=${1:-}; count=0
run_case() {
  case_name="$1"; shift
  [ -z "$filter" ] || [ "$filter" = "$case_name" ] || return 0
  setup
  "$@"
  count=$((count+1))
  printf 'PASS %s\n' "$case_name"
}
run_case invalid invalid
run_case collision-launch collision launch
run_case collision-asid collision asid
run_case collision-symlink collision symlink
run_case locked locked
run_case admission-collision admission_collision
for path in "${old_paths[@]}"; do
  run_case "mv-$path" move_failure "$path"
done
run_case mv-noop move_failure gemini/old.json noop
run_case mv-after move_failure gemini/old.json after
run_case mv-after-conflict forward_conflict
run_case screen-error screen_failure error
run_case screen-noop screen_failure noop
run_case screen-after screen_failure after
run_case rollback-error rollback_failure
run_case rollback-conflict rollback_conflict
run_case screen-rollback-error screen_rollback_failure
run_case success success all
run_case success-empty success empty
run_case success-delayed-screen success delay
[ "$count" -gt 0 ] || fail "unknown case: $filter"
printf 'PASS %s tests\n' "$count"
