#!/bin/bash
# Hermetic regression tests for Claude Code's native busy queued_input path.
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)
WK_PROJECTS_CONF=""

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cmd-claude-queue.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
export WK_SCRATCH_ROOT="$TMP/scratch"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
STATE="$TMP/state"
TEXT="$TMP/text"
COUNT="$TMP/stuff-count"
ENC=$(wk_encode_project_key "$PROJECT")
TRANSCRIPT="$HOME_DIR/.claude/projects/$ENC/session.jsonl"
mkdir -p "$HOME_DIR/.config/sc" "$PROJECT" "$(dirname "$TRANSCRIPT")" "$TMP/bin"
printf 'probe|%s|claude\n' "$PROJECT" > "$HOME_DIR/.config/sc/projects.conf"
: > "$TEXT"
: > "$TRANSCRIPT"
printf '0\n' > "$COUNT"

cat > "$TMP/bin/sleep" <<'SH'
#!/bin/bash
exit 0
SH
chmod +x "$TMP/bin/sleep"

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  printf 'There is a screen on:\n\t123.wk-probe\t(Detached)\n1 Socket in /tmp.\n'
  exit 0
fi
action=""
for arg in "$@"; do
  [ "${seen:-}" = 1 ] && { action="$arg"; break; }
  [ "$arg" = "-X" ] && seen=1
done
render() {
  case "$(<"$FAKE_STATE")" in
    busy) printf '· Thinking… (1s)\n──── test ────\n❯\302\240\n────────────────\n' ;;
    draft) printf '· Thinking… (1s)\n──── test ────\n❯\302\240%s\n────────────────\n' "$(<"$FAKE_TEXT")" ;;
    queued) printf '· Thinking… (1s)\n──── test ────\n❯\302\240Press up to edit queued messages\n────────────────\n' ;;
    choice) printf 'Do you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel · Tab to amend\n' ;;
    empty) printf '──── test ────\n❯\302\240\n────────────────\n' ;;
  esac
}
case "$action" in
  redisplay) exit 0 ;;
  hardcopy) render > "${!#}" ;;
  readreg) cp "${!#}" "$FAKE_TEXT" ;;
  paste) [ "$(<"$FAKE_STATE")" = busy ] && printf 'draft\n' > "$FAKE_STATE" ;;
  stuff)
    printf '%s\n' "$(( $(<"$FAKE_COUNT") + 1 ))" > "$FAKE_COUNT"
    if [ "$(<"$FAKE_STATE")" = draft ]; then
      if [ "${FAKE_QUEUE_RESULT:-queued}" = queued ]; then printf 'queued\n' > "$FAKE_STATE"; else printf 'empty\n' > "$FAKE_STATE"; fi
    fi
    ;;
esac
SH
chmod +x "$FAKE_SCREEN"

run_cmd() {
  HOME="$HOME_DIR" WK_CONF_DIR="$HOME_DIR/.config/sc" WK_SCREEN="$FAKE_SCREEN" \
    FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_COUNT="$COUNT" PATH="$TMP/bin:$PATH" \
    "$ROOT/bin/wk" cmd probe "$@"
}

printf 'busy\n' > "$STATE"
printf '0\n' > "$COUNT"
: > "$TEXT"
out=$(run_cmd 'queued instruction' --wait 0 2>&1)
[ "$out" = 'QUEUED probe' ] || { printf 'FAIL: busy command did not return QUEUED\n%s\n' "$out" >&2; exit 1; }
[ "$(<"$STATE")" = queued ] || { echo 'FAIL: busy command did not reach queued state' >&2; exit 1; }
[ "$(<"$COUNT")" = 1 ] || { echo 'FAIL: queue path did not send exactly one Enter' >&2; exit 1; }

printf 'busy\n' > "$STATE"
printf '0\n' > "$COUNT"
: > "$TEXT"
if out=$(run_cmd 'legacy busy instruction' --no-queue --wait 0 2>&1); then
  printf 'FAIL: --no-queue unexpectedly succeeded\n%s\n' "$out" >&2; exit 1
fi
[[ "$out" == *'session busy 123.wk-probe: 後で再試行'* ]] || { printf 'FAIL: --no-queue did not retain busy refusal\n%s\n' "$out" >&2; exit 1; }
[ "$(<"$TEXT")" = '' ] || { echo 'FAIL: --no-queue wrote to composer' >&2; exit 1; }
[ "$(<"$COUNT")" = 0 ] || { echo 'FAIL: --no-queue sent Enter' >&2; exit 1; }

printf 'choice\n' > "$STATE"
: > "$TEXT"
if out=$(run_cmd 'must not queue through choice' --wait 0 2>&1); then
  printf 'FAIL: choice dialog unexpectedly queued\n%s\n' "$out" >&2; exit 1
fi
[[ "$out" == *'pending choice dialog'* ]] || { printf 'FAIL: choice dialog was not preserved\n%s\n' "$out" >&2; exit 1; }
[ "$(<"$TEXT")" = '' ] || { echo 'FAIL: choice dialog wrote to composer' >&2; exit 1; }

printf 'busy\n' > "$STATE"
printf '0\n' > "$COUNT"
: > "$TEXT"
if out=$(FAKE_QUEUE_RESULT=empty run_cmd 'queue confirmation failure' --wait 0 2>&1); then
  printf 'FAIL: unconfirmed queue unexpectedly succeeded\n%s\n' "$out" >&2; exit 1
fi
[[ "$out" == *'queued_inputを確認できませんでした'* ]] || { printf 'FAIL: unconfirmed queue was not reported\n%s\n' "$out" >&2; exit 1; }

printf 'PASS 4 tests\n'
