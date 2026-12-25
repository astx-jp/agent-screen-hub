#!/bin/bash
# Real-process regression tests for the hard kill path: the claude descendant of the
# screen server must not survive as an orphan, residue must be reported with a
# non-zero exit, and --name matching must not catch sibling windows (foo-1 vs foo-10).
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-kill-hard.XXXXXX")"
CLEAN_PIDS="$TMP/pids"
: > "$CLEAN_PIDS"
cleanup() {
  while read -r p; do kill -KILL "$p" 2>/dev/null || true; done < "$CLEAN_PIDS"
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

HOME_DIR="$TMP/home"
mkdir -p "$HOME_DIR/.config/sc"
STATE="$TMP/state"   # one file per live fake session: <logical> -> server pid
mkdir -p "$STATE"

# Fake screen server: spawns a claude-like child (name in argv) and idles.
# $1=logical name, $2=ignore TERM (1/0).  Prints the server pid; child pid goes to $STATE/<n>.child
spawn_session() {
  local logical="$1" ignore="$2" name="${1#wk-}" trap_cmd=""
  [ "$ignore" = 1 ] && trap_cmd='trap "" TERM HUP;'
  bash -c "
    bash -c '$trap_cmd while :; do sleep 0.2; done' claude --remote-control --name $name &
    echo \$! > '$STATE/$logical.child'
    while :; do sleep 0.2; done
  " >/dev/null 2>&1 &
  local spid=$!; disown "$spid"
  echo "$spid" >> "$CLEAN_PIDS"
  echo "$spid" > "$STATE/$logical.server"
  for _ in $(seq 50); do [ -s "$STATE/$logical.child" ] && break; sleep 0.1; done
  cat "$STATE/$logical.child" >> "$CLEAN_PIDS"
}
# A claude-like process outside any screen tree (already orphaned / sibling window).
spawn_loose() { # $1=name $2=ignore TERM
  local trap_cmd=""; [ "$2" = 1 ] && trap_cmd='trap "" TERM HUP;'
  bash -c "$trap_cmd while :; do sleep 0.2; done" claude --remote-control --name "$1" >/dev/null 2>&1 &
  LOOSE_PID=$!; disown "$LOOSE_PID"; echo "$LOOSE_PID" >> "$CLEAN_PIDS"
}

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
# -ls lists sessions whose server pid is alive; quit kills only the server (children
# are orphaned exactly like the real incident); everything else is a no-op.
if [ "${1:-}" = "-ls" ]; then
  echo "There are screens on:"
  for f in "$FAKE_STATE"/*.server; do
    [ -e "$f" ] || continue
    l=$(basename "$f" .server); p=$(<"$f")
    kill -0 "$p" 2>/dev/null && printf '\t%s.%s\t(Detached)\n' "$p" "$l"
  done
  exit 0
fi
if [ "${1:-}" = "-S" ]; then
  id="$2"; shift 2
  case "${1:-}" in
    -X) [ "${2:-}" = quit ] && { p="${id%%.*}"; kill -0 "$p" 2>/dev/null && kill -KILL "$p" && exit 0; exit 1; } ;;
  esac
fi
exit 0
SH
chmod +x "$FAKE_SCREEN"

run_wk() { HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" FAKE_STATE="$STATE" WK_HARD_KILL_TERM_WAIT=1 \
  "$ROOT/bin/wk" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
alive() { kill -0 "$1" 2>/dev/null && [ "$(ps -p "$1" -o stat= | tr -d ' ' | cut -c1)" != Z ]; }

# 1) wk kill --hard: TERM-ignoring claude child is KILLed; sibling foo-10 survives.
spawn_session wk-foo-1 1
child1=$(<"$STATE/wk-foo-1.child")
spawn_session wk-foo-10 1
child10=$(<"$STATE/wk-foo-10.child")
alive "$child1" || fail "setup: child of foo-1 not running"
run_wk kill --hard foo-1 > "$TMP/o1" 2> "$TMP/e1" || { cat "$TMP/o1" "$TMP/e1" >&2; fail "kill --hard foo-1 returned non-zero"; }
grep -q 'hard-killed' "$TMP/o1" || fail "no hard-killed message"
alive "$child1" && fail "claude child of foo-1 survived hard kill (orphan)"
alive "$child10" || fail "kill --hard foo-1 caught sibling foo-10 (substring match)"
grep -q 'KILL' "$TMP/e1" || fail "TERM-ignoring child was not escalated to KILL"

# 2) Cooperative child dies on TERM, no KILL escalation needed.
spawn_session wk-coop 0
childc=$(<"$STATE/wk-coop.child")
run_wk kill --hard coop > "$TMP/o2" 2> "$TMP/e2" || fail "kill --hard coop returned non-zero"
alive "$childc" && fail "cooperative child survived"
grep -q 'KILL:' "$TMP/e2" && fail "needless KILL escalation"

# 3) Residue: a --name match outside the screen tree is not killed but reported, non-zero.
spawn_session wk-resid 0
spawn_loose resid 1; loose=$LOOSE_PID
if run_wk kill --hard resid > "$TMP/o3" 2> "$TMP/e3"; then fail "residual remote-control --name was not reported as failure"; fi
grep -q 'remote-control --name resid' "$TMP/e3" || fail "residue message missing"
alive "$loose" || fail "unrelated-tree process was killed (should only be reported)"
kill -KILL "$loose" 2>/dev/null || true

# 4) wk killall --hard goes through the same path.
rm -f "$STATE"/*
spawn_session wk-a-1 1; ca=$(<"$STATE/wk-a-1.child")
spawn_session wk-a-2 1; cb=$(<"$STATE/wk-a-2.child")
run_wk killall --hard > "$TMP/o4" 2> "$TMP/e4" || { cat "$TMP/o4" "$TMP/e4" >&2; fail "killall --hard returned non-zero"; }
alive "$ca" && fail "killall left orphan a-1"
alive "$cb" && fail "killall left orphan a-2"

# 5) killall --hard exits non-zero if any session leaves residue.
spawn_session wk-b-1 0
spawn_loose b-1 1; loose=$LOOSE_PID
if run_wk killall --hard > "$TMP/o5" 2> "$TMP/e5"; then fail "killall ignored residue"; fi
kill -KILL "$loose" 2>/dev/null || true

# 6) ps failure must never be read as "nothing left".  FAKE_PS_FAIL selects which calls fail:
#    all / once (first process listing only) / stat (per-pid lookups only).
REAL_PS="$(command -v ps)"
mkdir -p "$TMP/ps-bin"
cat > "$TMP/ps-bin/ps" <<SH
#!/bin/bash
case "\$FAKE_PS_FAIL" in
  all) exit 1 ;;
  once) if [ "\$1" = -axo ] && [ ! -e "$TMP/ps-failed" ]; then touch "$TMP/ps-failed"; exit 1; fi ;;
  stat) [ "\$1" = -axo ] || exit 1 ;;
esac
exec "$REAL_PS" "\$@"
SH
chmod +x "$TMP/ps-bin/ps"
rm -f "$STATE"/*

# 6a) ps never works: descendants cannot be determined, so the result is not a success.
spawn_session wk-nops 1
if PATH="$TMP/ps-bin:$PATH" FAKE_PS_FAIL=all run_wk kill --hard nops > "$TMP/o6" 2> "$TMP/e6"; then
  fail "kill --hard reported success although ps failed"
fi
grep -q 'ps に失敗' "$TMP/e6" || fail "ps failure is not explained"

# 6b) One transient failure is retried and the child is still found and killed.
spawn_session wk-once 1; childo=$(<"$STATE/wk-once.child")
PATH="$TMP/ps-bin:$PATH" FAKE_PS_FAIL=once run_wk kill --hard once > "$TMP/o7" 2> "$TMP/e7" \
  || { cat "$TMP/e7" >&2; fail "transient ps failure was not retried"; }
[ -e "$TMP/ps-failed" ] || fail "setup: fake ps was not used"
alive "$childo" && fail "child survived after a transient ps failure"

# 6c) Per-pid lookups fail: a pid that still accepts signals counts as alive.
spawn_session wk-stat 1; childs=$(<"$STATE/wk-stat.child")
PATH="$TMP/ps-bin:$PATH" FAKE_PS_FAIL=stat run_wk kill --hard stat > "$TMP/o8" 2> "$TMP/e8" \
  || { cat "$TMP/e8" >&2; fail "kill --hard stat returned non-zero"; }
alive "$childs" && fail "child survived when per-pid ps failed"

echo "PASS: test_wk_kill_hard"
