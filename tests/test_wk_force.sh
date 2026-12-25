#!/bin/bash
# Mock-only regression tests for one-shot --force composer clearing.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

# A wk-managed session (this script may itself be running inside one) exports
# WK_PROJECTS_CONF/WK_CONF_DIR pointing at the real config. bin/wk's own
# default (`${WK_PROJECTS_CONF:-$WK_CONF_DIR/projects.conf}`) only kicks in
# when unset/null, so an inherited non-empty value silently overrides every
# WK_CONF_DIR="$HOME_DIR/..." below and this test resolves real sessions
# instead of the fixtures (2026-10-02, observed via WK_PROJECTS_CONF already
# set to ~/.config/sc/projects.conf in this environment).
WK_PROJECTS_CONF=""

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# /tmp 既定を使わず wk の scratchpad 配下に作る。
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-force.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
# wk が作る scratchpad も実環境へ漏らさずテスト用 TMP 内に閉じる。
export WK_SCRATCH_ROOT="$TMP/scratch"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
STATE="$TMP/state"
TEXT="$TMP/text"
CONTROL_C_COUNT="$TMP/control-c-count"
ENC=$(wk_encode_project_key "$PROJECT")
TRANSCRIPT="$HOME_DIR/.claude/projects/$ENC/session.jsonl"
mkdir -p "$HOME_DIR/.config/sc" "$PROJECT" "$(dirname "$TRANSCRIPT")" "$TMP/bin"
printf 'probe|%s|claude\n' "$PROJECT" > "$HOME_DIR/.config/sc/projects.conf"
: > "$TEXT"
: > "$TRANSCRIPT"
printf '0\n' > "$CONTROL_C_COUNT"
printf '1\n' > "$TMP/alive"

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
  if [ "$(<"$FAKE_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\n\t123.wk-%s\t(Detached)\n1 Socket in /tmp.\n' "${FAKE_SCREEN_NAME:-probe}"
  else
    printf 'No Sockets found in /tmp.\n'
  fi
  exit 0
fi
action=""
for arg in "$@"; do
  [ "${seen:-}" = 1 ] && { action="$arg"; break; }
  [ "$arg" = "-X" ] && seen=1
done
render() {
  case "$(<"$FAKE_STATE")" in
    empty) printf '──── test ────\n❯ \n────────────────\n' ;;
    draft|uncleared) printf '──── test ────\n❯\302\240retained draft\n────────────────\n' ;;
    queued) printf '  ❯ queued user input\n──── test ────\n❯ Press up to edit queued messages\n────────────────\n' ;;
    choice) printf 'Do you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel · Tab to amend\n' ;;
    busy) printf '· Thinking… (1s)\n──── test ────\n❯ \n────────────────\n' ;;
    sent) printf '──── test ────\n❯ \n────────────────\n' ;;
  esac
}
case "$action" in
  redisplay) exit 0 ;;
  hardcopy) render > "${!#}" ;;
  readreg) cp "${!#}" "$FAKE_TEXT" ;;
  paste) printf 'sent\n' > "$FAKE_STATE" ;;
  stuff)
    payload="${!#}"
    if [ "$payload" = $'\003' ]; then
      count=$(<"$FAKE_CONTROL_C_COUNT")
      printf '%s\n' "$((count + 1))" > "$FAKE_CONTROL_C_COUNT"
      [ "$(<"$FAKE_STATE")" != draft ] || printf 'empty\n' > "$FAKE_STATE"
    elif [ "$(<"$FAKE_STATE")" = sent ]; then
      printf '{"type":"user","message":{"content":"%s"}}\n' "$(<"$FAKE_TEXT")" >> "$FAKE_TRANSCRIPT"
      printf 'empty\n' > "$FAKE_STATE"
    fi
    ;;
  quit) printf '0\n' > "$FAKE_ALIVE" ;;
esac
SH
chmod +x "$FAKE_SCREEN"

run_force() {
  HOME="$HOME_DIR" WK_CONF_DIR="$HOME_DIR/.config/sc" WK_SCREEN="$FAKE_SCREEN" \
    FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$TRANSCRIPT" \
    FAKE_CONTROL_C_COUNT="$CONTROL_C_COUNT" FAKE_ALIVE="$TMP/alive" PATH="$TMP/bin:$PATH" \
    "$ROOT/bin/wk" cmd probe --force --wait 0 'force probe'
}

assert_count() {
  [ "$(<"$CONTROL_C_COUNT")" = "$1" ] || {
    echo "FAIL: expected $1 Ctrl+C injections, got $(<"$CONTROL_C_COUNT")" >&2; exit 1;
  }
}

printf 'empty\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
run_force > "$TMP/empty.out" 2> "$TMP/empty.err"
assert_count 0

printf 'draft\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
run_force > "$TMP/draft.out" 2> "$TMP/draft.err"
assert_count 1

printf 'uncleared\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
if run_force > "$TMP/uncleared.out" 2> "$TMP/uncleared.err"; then
  echo 'FAIL: uncleared composer unexpectedly sent a command' >&2; exit 1
fi
assert_count 1
grep -Fq 'no second Ctrl+C was sent' "$TMP/uncleared.err" || {
  echo 'FAIL: uncleared composer failure did not disclose one-shot limit' >&2; exit 1;
}

printf 'choice\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
if run_force > "$TMP/choice.out" 2> "$TMP/choice.err"; then
  echo 'FAIL: waiting choice unexpectedly accepted --force' >&2; exit 1
fi
assert_count 0

printf 'busy\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
if run_force > "$TMP/busy.out" 2> "$TMP/busy.err"; then
  echo 'FAIL: busy session unexpectedly accepted --force' >&2; exit 1
fi
assert_count 0
grep -Fq 'cannot run while the session is busy' "$TMP/busy.err" || {
  echo 'FAIL: busy --force refusal was unclear' >&2; exit 1;
}

printf 'queued\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
if run_force > "$TMP/queued.out" 2> "$TMP/queued.err"; then
  echo 'FAIL: queued input unexpectedly accepted --force' >&2; exit 1
fi
assert_count 0

# archive --apply --force is explicit-name-only and forwards the same one-shot
# clearing behavior before it submits the summary prompt.
archive_name="forcearchive"
archive_sid="11111111-1111-4111-8111-111111111111"
mkdir -p "$HOME_DIR/.local/share/wk-spawn/sid"
printf '%s\t%s\t-\tlaunch\n' "$archive_sid" "$PROJECT" > "$HOME_DIR/.local/share/wk-spawn/sid/$archive_name.sid"
: > "$(dirname "$TRANSCRIPT")/$archive_sid.jsonl"
printf 'draft\n' > "$STATE"
printf '0\n' > "$CONTROL_C_COUNT"
printf '1\n' > "$TMP/alive"
HOME="$HOME_DIR" WK_CONF_DIR="$HOME_DIR/.config/sc" WK_SCREEN="$FAKE_SCREEN" \
  FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$(dirname "$TRANSCRIPT")/$archive_sid.jsonl" \
  FAKE_CONTROL_C_COUNT="$CONTROL_C_COUNT" FAKE_ALIVE="$TMP/alive" FAKE_SCREEN_NAME="$archive_name" PATH="$TMP/bin:$PATH" \
  "$ROOT/bin/wk" archive --apply --force "$archive_name" > "$TMP/archive.out" 2> "$TMP/archive.err"
assert_count 1
grep -Fq "ARCHIVED $archive_name" "$TMP/archive.out" || {
  echo 'FAIL: archive --force did not archive its explicit session' >&2; exit 1;
}
if HOME="$HOME_DIR" WK_CONF_DIR="$HOME_DIR/.config/sc" WK_SCREEN="$FAKE_SCREEN" \
  FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$TRANSCRIPT" \
  FAKE_CONTROL_C_COUNT="$CONTROL_C_COUNT" FAKE_ALIVE="$TMP/alive" PATH="$TMP/bin:$PATH" \
  "$ROOT/bin/wk" archive --apply --force > "$TMP/archive-no-name.out" 2> "$TMP/archive-no-name.err"; then
  echo 'FAIL: unnamed archive --force unexpectedly succeeded' >&2; exit 1
fi
grep -Fq -- '--force requires an explicit session name' "$TMP/archive-no-name.err" || {
  echo 'FAIL: unnamed archive --force refusal was unclear' >&2; exit 1;
}

printf 'PASS 8 tests\n'
