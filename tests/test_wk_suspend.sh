#!/bin/bash
# Mock-only suspend/resume lifecycle and cleanup regressions.
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/wk-suspend.XXXXXX")
trap 'rm -rf "$TMP"' EXIT INT TERM
export HOME="$TMP/home" WK_SKIP_CODEX=1 WK_SCRATCH_ROOT="$TMP/scratch"
export WK_SCREEN="$TMP/screen" FAKE_ALIVE="$TMP/alive" WK_REQ_ARGS="$TMP/args"
mkdir -p "$HOME/.local/share/wk-spawn/sid" "$TMP/project" "$TMP/bin"
SID_DIR="$HOME/.local/share/wk-spawn/sid"
project=$(cd "$TMP/project" && pwd -P)
sid=11111111-1111-4111-8111-111111111111
enc=$(wk_encode_project_key "$project")
mkdir -p "$HOME/.claude/projects/$enc"
printf '%s\t%s\t-\tlaunch\n' "$sid" "$project" > "$SID_DIR/demo.sid"
: > "$HOME/.claude/projects/$enc/$sid.jsonl"
cat > "$WK_SCREEN" <<'SH'
#!/bin/bash
if [ "${1:-}" = -ls ]; then
  [ "$(cat "$FAKE_ALIVE")" = 1 ] && printf '\t999999.wk-demo\t(Remote or dead)\n'
  exit 0
fi
case "$*" in
  *hardcopy*) printf '────────────────\n❯\302\240%s\n────────────────\n' "$(cat "$FAKE_ALIVE.paste" 2>/dev/null)" > "${!#}" ;;
  *readreg*) cp "${!#}" "$FAKE_ALIVE.paste" ;;
  *stuff*)
    if [ "${!#}" = $'\r' ] && [ -f "$FAKE_ALIVE.paste" ]; then
      [ ! -f "$SID_DIR/demo.suspended" ] || echo present > "$FAKE_ALIVE.marker-before-kill"
      [ "${FAKE_STOP_FAIL:-0}" = 1 ] || echo 0 > "$FAKE_ALIVE"
    fi ;;
  *-wipe*) echo wiped > "$FAKE_ALIVE.wiped" ;;
esac
exit 0
SH
cat > "$TMP/bin/wk-req" <<'SH'
#!/bin/bash
printf '%s\n' "$*" > "$WK_REQ_ARGS"
exit "${FAKE_REQ_RC:-0}"
SH
chmod +x "$WK_SCREEN" "$TMP/bin/wk-req"
export PATH="$TMP/bin:$PATH"
export SID_DIR
run() { "$ROOT/bin/wk" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
wait_for() { for ((i=0; i<200; i++)); do [ -e "$1" ] && return 0; sleep 0.1; done; return 1; }
echo 1 > "$FAKE_ALIVE"
if env -u STY "$ROOT/bin/wk" suspend > "$TMP/out" 2>&1; then fail 'outside screen accepted'; fi
grep -Fq 'usage: sc suspend' "$TMP/out" || fail 'missing self usage'
if STY=999999.other run suspend --self > /dev/null 2>&1; then fail 'unmanaged STY accepted'; fi
if STY=123.wk-demo run suspend > /dev/null 2>&1; then fail 'wrong STY accepted'; fi
STY=999999.wk-demo run suspend > "$TMP/out" || fail 'self suspend failed'
grep -Fq 'suspend scheduled demo' "$TMP/out" || fail 'self success missing'
[ -s "$SID_DIR/demo.suspended" ] || fail 'self marker missing on return'
wait_for "$FAKE_ALIVE.marker-before-kill" || fail 'worker did not see marker before kill'
for ((i=0; i<200; i++)); do [ "$(cat "$FAKE_ALIVE")" = 0 ] && break; sleep 0.1; done
[ "$(cat "$FAKE_ALIVE")" = 0 ] || fail 'worker did not stop session'
run resume demo > /dev/null || fail 'self resume failed'
echo 1 > "$FAKE_ALIVE"
rm -f "$FAKE_ALIVE.marker-before-kill"
STY=999999.wk-demo run suspend --self > "$TMP/out" || fail 'explicit self suspend failed'
wait_for "$FAKE_ALIVE.marker-before-kill" || fail 'explicit self worker did not run'
for ((i=0; i<200; i++)); do [ "$(cat "$FAKE_ALIVE")" = 0 ] && break; sleep 0.1; done
run resume demo > /dev/null || fail 'explicit self resume failed'
echo 1 > "$FAKE_ALIVE"
FAKE_STOP_FAIL=1 STY=999999.wk-demo run suspend --self > "$TMP/out" || fail 'failure case did not schedule'
for ((i=0; i<250; i++)); do
  grep -Fq 'background kill failed' "$HOME/.local/share/wk-spawn/suspend.log" && break
  sleep 0.1
done
grep -Fq 'background kill failed' "$HOME/.local/share/wk-spawn/suspend.log" || fail 'worker failure not logged'
[ ! -e "$SID_DIR/demo.suspended" ] && [ "$(cat "$FAKE_ALIVE")" = 1 ] || fail 'failure did not remove marker'
echo 1 > "$FAKE_ALIVE"
run suspend demo > "$TMP/out" || fail 'suspend failed'
[ -s "$SID_DIR/demo.suspended" ] && [ "$(cat "$FAKE_ALIVE")" = 0 ] || fail 'marker or stop missing'
run ls > "$TMP/out"
grep -Fq 'demo  suspended' "$TMP/out" || fail 'ls missing suspended'
if run suspend demo > /dev/null 2>&1; then fail 'duplicate suspend accepted'; fi
if run resume missing > /dev/null 2>&1; then fail 'missing marker accepted'; fi
FAKE_REQ_RC=1 run resume demo > /dev/null 2>&1 && fail 'failed resume accepted'
[ -f "$SID_DIR/demo.suspended" ] || fail 'failed resume removed marker'
run resume demo > "$TMP/out" || fail 'resume failed'
grep -Fxq -- "demo --exact-name --resume $sid --agent claude $project" "$WK_REQ_ARGS" || fail 'wrong resume args'
[ ! -e "$SID_DIR/demo.suspended" ] || fail 'resume retained marker'
echo 1 > "$FAKE_ALIVE"
rm "$SID_DIR/demo.sid"
if run suspend demo > /dev/null 2>&1; then fail 'missing sid accepted'; fi
[ "$(cat "$FAKE_ALIVE")" = 1 ] && [ ! -e "$SID_DIR/demo.suspended" ] || fail 'failed recovery changed session'
printf '%s\t%s\t-\tlaunch\n' "$sid" "$project" > "$SID_DIR/demo.sid"
date > "$SID_DIR/demo.suspended"
run ls > "$TMP/out"
grep -Fq 'demo  suspended' "$TMP/out" || fail 'ls missing marker with socket'
if grep -Fq '999999.wk-demo' "$TMP/out"; then fail 'ls displayed suspended socket as dead'; fi
export WK_ASID_DIR="$TMP/asid" WK_GUI_ASID=200
wk_asid_record 999999.wk-demo 100
run stale --apply > "$TMP/out" || fail 'stale failed'
grep -Fq '(no stale-generation windows)' "$TMP/out" || fail 'stale included suspended'
[ "$(cat "$FAKE_ALIVE")" = 1 ] || fail 'stale stopped suspended session'
if run cleanup-apply demo > /dev/null 2>&1; then fail 'cleanup accepted suspended'; fi
[ ! -e "$FAKE_ALIVE.wiped" ] && [ -f "$SID_DIR/demo.sid" ] && [ -f "$HOME/.claude/projects/$enc/$sid.jsonl" ] || fail 'cleanup changed suspended data'
WK_ARCHIVE_IDLE_DAYS=0 run archive --apply > "$TMP/out" || fail 'archive failed'
[ "$(cat "$FAKE_ALIVE")" = 1 ] || fail 'archive stopped suspended session'
echo 'PASS: test_wk_suspend'
