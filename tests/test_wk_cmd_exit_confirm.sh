#!/bin/bash
# Mock-only regression: wk cmd <name> /exit must not report a delivery
# failure when the screen session has legitimately ended by the time the
# post-send composer recheck runs.
set -euo pipefail
# Never source the caller's sc.conf: it can replace the fake screen with the real one.
unset SC_CONF_FILE WK_CONF_DIR

# See test_wk_force.sh for why this must be neutralized: a wk-managed session
# (this script may itself be running inside one) can already export
# WK_PROJECTS_CONF, which silently overrides every WK_CONF_DIR="$HOME_DIR/..."
# below.
WK_PROJECTS_CONF=""

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cmd-exit.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
export WK_TMP_DIR="$TMP/wk"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
STATE="$TMP/state"
TEXT="$TMP/text"
ENC="-${PROJECT#/}"; ENC=${ENC//\//-}
TRANSCRIPT="$HOME_DIR/.claude/projects/$ENC/session.jsonl"
mkdir -p "$HOME_DIR/.config/sc" "$PROJECT" "$(dirname "$TRANSCRIPT")"
printf 'probe|%s|claude\n' "$PROJECT" > "$HOME_DIR/.config/sc/projects.conf"
printf 'empty\n' > "$STATE"
: > "$TEXT"
: > "$TRANSCRIPT"

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  if [ "$(<"$FAKE_STATE")" = "ended" ]; then
    printf 'No Sockets found in /tmp.\n' >&2
    exit 1
  fi
  printf 'There is a screen on:\n\t123.wk-probe\t(Detached)\n1 Socket in /tmp.\n'
  exit 0
fi
action=""
for arg in "$@"; do
  [ "$arg" = "-X" ] && { action_seen=1; continue; }
  [ "${action_seen:-}" = 1 ] && { action="$arg"; break; }
done
case "$action" in
  redisplay)
    [ "$(<"$FAKE_STATE")" != "ended" ] || exit 1
    exit 0
    ;;
  hardcopy)
    [ "$(<"$FAKE_STATE")" != "ended" ] || exit 1
    output="${!#}"
    case "$(<"$FAKE_STATE")" in
      empty) printf '──── test ────\n❯\302\240\n────────────────\n' > "$output" ;;
      match) printf '──── test ────\n❯\302\240%s\n────────────────\n' "$(<"$FAKE_TEXT")" > "$output" ;;
    esac
    ;;
  readreg) cp "${!#}" "$FAKE_TEXT" ;;
  paste) printf 'match\n' > "$FAKE_STATE" ;;
  stuff)
    count_file="$FAKE_STATE.count"
    count=0; [ ! -f "$count_file" ] || count=$(<"$count_file")
    count=$((count + 1)); printf '%s\n' "$count" > "$count_file"
    if [ "$count" -eq 1 ]; then
      # /exit lands in the transcript and the session exits for good right
      # after, before wk cmd's own post-delivery composer recheck runs.
      printf '{"type":"user","message":{"content":"%s"}}\n' "$(<"$FAKE_TEXT")" >> "$FAKE_TRANSCRIPT"
      printf 'ended\n' > "$FAKE_STATE"
    fi
    ;;
esac
SH
chmod +x "$FAKE_SCREEN"

output=$(HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" WK_CONF_DIR="$HOME_DIR/.config/sc" \
  FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$TRANSCRIPT" \
  "$ROOT/bin/wk" cmd probe '/exit' --wait 0 2>&1) && rc=0 || rc=$?
[ "$rc" -eq 0 ] || {
  printf 'FAIL: /exit after the session ended was reported as a failure (rc=%s)\n%s\n' "$rc" "$output" >&2
  exit 1
}
[[ "$output" != *'FAILED'* ]] || {
  printf 'FAIL: output still contains a FAILED line\n%s\n' "$output" >&2
  exit 1
}
[[ "$output" == *'sent+delivered'* ]] || {
  printf 'FAIL: missing sent+delivered confirmation\n%s\n' "$output" >&2
  exit 1
}
printf 'PASS 1 test\n'
