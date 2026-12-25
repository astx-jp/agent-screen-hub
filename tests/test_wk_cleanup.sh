#!/bin/bash
# Hermetic tests for the read-only cleanup plan and the deliberately narrow
# cleanup-apply path.  The fake screen only changes fixture rows; it never
# creates or touches a real screen socket.
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cleanup.XXXXXX")"
trap 'kill "${LIVE_PID:-}" 2>/dev/null || true; rm -rf "$TMP"' EXIT INT TERM
HOME_DIR="$TMP/home"
ROWS="$TMP/rows"
mkdir -p "$HOME_DIR/.config/sc" "$TMP/bin"

/bin/sleep 60 & LIVE_PID=$!
dead_pid=999999

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
rows="$FAKE_ROWS"
if [ "${1:-}" = "-ls" ]; then
  if [ "${FAKE_FLIP:-0}" = 1 ]; then
    n=0; [ -f "$FAKE_COUNT" ] && n=$(<"$FAKE_COUNT")
    n=$((n + 1)); printf '%s\n' "$n" > "$FAKE_COUNT"
    if [ "$n" -ge 2 ]; then
      printf 'There is a screen on:\n\t%s.wk-flip\t(Detached)\n' "$FAKE_LIVE_PID"
      exit 0
    fi
  fi
  printf 'There are screens on:\n'
  while IFS=$'\t' read -r id status; do
    [ -n "${id:-}" ] || continue
    printf '\t%s\t%s\n' "$id" "$status"
  done < "$rows"
  exit 0
fi
if [ "${1:-}" = "-wipe" ]; then
  target="${2:-}"
  awk -F '\t' -v target="$target" '$1 != target' "$rows" > "$rows.next"
  mv "$rows.next" "$rows"
  exit 1  # 実機の screen -wipe は除去に成功しても非ゼロで終了する(2026-10-09 実測)
fi
exit 1
SH
chmod +x "$FAKE_SCREEN"

run_wk() {
  HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" FAKE_ROWS="$ROWS" FAKE_LIVE_PID="$LIVE_PID" \
    FAKE_COUNT="$TMP/count" "$ROOT/bin/wk" "$@"
}
fail() { echo "FAIL: $*" >&2; exit 1; }

# cleanup reports all three states.  The dead entry also exposes only the
# ledger-derived transcript identity; it does not alter the ledger.
project="$TMP/project"
enc=$(wk_encode_project_key "$project")
sid=11111111-1111-4111-8111-111111111111
mkdir -p "$project" "$HOME_DIR/.local/share/wk-spawn/sid" "$HOME_DIR/.claude/projects/$enc"
printf '%s\t%s\t-\tlaunch\n' "$sid" "$project" > "$HOME_DIR/.local/share/wk-spawn/sid/dead.sid"
: > "$HOME_DIR/.claude/projects/$enc/$sid.jsonl"
printf '%s.wk-alive\t(Detached)\n%s.wk-dead\t(Remote or dead)\n%s.rc-unknown\t(Remote or dead)\n' \
  "$LIVE_PID" "$dead_pid" "$LIVE_PID" > "$ROWS"
run_wk cleanup > "$TMP/cleanup.out"
grep -Fq "alive   $LIVE_PID.wk-alive" "$TMP/cleanup.out" || { cat "$TMP/cleanup.out" >&2; fail "alive missing"; }
grep -Fq "dead    $dead_pid.wk-dead" "$TMP/cleanup.out" || { cat "$TMP/cleanup.out" >&2; fail "dead missing"; }
grep -Fq "sid=present transcript=$HOME_DIR/.claude/projects/$enc/$sid.jsonl" "$TMP/cleanup.out" || fail "dead transcript missing"
grep -Fq 'kill -0 reports no such process and ps has no PID' "$TMP/cleanup.out" || fail "death reason missing"
grep -Fq "unknown $LIVE_PID.rc-unknown" "$TMP/cleanup.out" || { cat "$TMP/cleanup.out" >&2; fail "unknown missing"; }

# A name with two sockets is rejected; a complete PID.wk-name removes exactly
# one dead socket, then verifies it disappeared.  Ledger/transcript remain.
printf '%s.wk-dupe\t(Remote or dead)\n%s.rc-dupe\t(Remote or dead)\n' "$dead_pid" 999998 > "$ROWS"
if run_wk cleanup-apply dupe > "$TMP/dupe.out" 2> "$TMP/dupe.err"; then fail "ambiguous name was accepted"; fi
grep -Fq 'multiple matches' "$TMP/dupe.err" || fail "ambiguous-name refusal missing"
run_wk cleanup-apply "$dead_pid.wk-dupe" > "$TMP/apply.out"
grep -Fq "REMOVED $dead_pid.wk-dupe" "$TMP/apply.out" || { cat "$TMP/apply.out" >&2; fail "removal not reported"; }
grep -Fq '999998.rc-dupe' "$ROWS" || fail "targeted wipe removed another socket"
[ -f "$HOME_DIR/.local/share/wk-spawn/sid/dead.sid" ] || fail "SID ledger was changed"
[ -f "$HOME_DIR/.claude/projects/$enc/$sid.jsonl" ] || fail "transcript was changed"

# The listing can change between selection and apply.  A socket that becomes
# alive at the final recheck must not be wiped.
printf '%s.wk-flip\t(Remote or dead)\n' "$LIVE_PID" > "$ROWS"
rm -f "$TMP/count"
if HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" FAKE_ROWS="$ROWS" FAKE_LIVE_PID="$LIVE_PID" \
  FAKE_COUNT="$TMP/count" FAKE_FLIP=1 "$ROOT/bin/wk" cleanup-apply flip > "$TMP/flip.out" 2> "$TMP/flip.err"; then
  fail "recheck accepted a now-alive socket"
fi
grep -Fq 'recheck is alive' "$TMP/flip.err" || { cat "$TMP/flip.err" >&2; fail "recheck refusal missing"; }
grep -Fq "$LIVE_PID.wk-flip" "$ROWS" || fail "recheck refusal wiped socket"

echo "PASS: test_wk_cleanup"
