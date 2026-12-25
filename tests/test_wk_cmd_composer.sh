#!/bin/bash
# Mock-only regression for wk cmd's post-send composer confirmation.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

# See test_wk_force.sh for why this must be neutralized: a wk-managed session
# (this script may itself be running inside one) can already export
# WK_PROJECTS_CONF, which silently overrides every WK_CONF_DIR="$HOME_DIR/..."
# below.
WK_PROJECTS_CONF=""

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# /tmp 既定を使わず wk の scratchpad 配下に作る。
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cmd-composer.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
# wk が作る scratchpad も実環境へ漏らさずテスト用 TMP 内に閉じる。
export WK_SCRATCH_ROOT="$TMP/scratch"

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
  printf 'There is a screen on:\n\t123.wk-probe\t(Detached)\n1 Socket in /tmp.\n'
  exit 0
fi
action=""
for arg in "$@"; do
  [ "$arg" = "-X" ] && { action_seen=1; continue; }
  [ "${action_seen:-}" = 1 ] && { action="$arg"; break; }
done
case "$action" in
  redisplay) exit 0 ;;
  hardcopy)
    output="${!#}"
    case "$(<"$FAKE_STATE")" in
      empty) printf '──── test ────\n❯\302\240\n────────────────\n' > "$output" ;;
      match) printf '──── test ────\n❯\302\240%s\n────────────────\n' "$(<"$FAKE_TEXT")" > "$output" ;;
      other) printf '──── test ────\n❯\302\240unrelated suggestion\n────────────────\n' > "$output" ;;
    esac
    ;;
  readreg) cp "${!#}" "$FAKE_TEXT" ;;
  paste)
    if [ "${FAKE_MODE:-retry}" = other ]; then printf 'other\n' > "$FAKE_STATE"
    else printf 'match\n' > "$FAKE_STATE"; fi
    ;;
  stuff)
    count_file="$FAKE_STATE.count"
    count=0; [ ! -f "$count_file" ] || count=$(<"$count_file")
    count=$((count + 1)); printf '%s\n' "$count" > "$count_file"
    if [ "${FAKE_MODE:-retry}" = other ] && [ "$count" -eq 1 ]; then
      printf '{"type":"user","message":{"content":"%s"}}\n' "$(<"$FAKE_TEXT")" >> "$FAKE_TRANSCRIPT"
    elif [ "$count" -ge 2 ]; then
      printf 'empty\n' > "$FAKE_STATE"
      printf '{"type":"user","message":{"content":"%s"}}\n' "$(<"$FAKE_TEXT")" >> "$FAKE_TRANSCRIPT"
    fi
    ;;
esac
SH
chmod +x "$FAKE_SCREEN"

output=$(HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" WK_CONF_DIR="$HOME_DIR/.config/sc" \
  FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$TRANSCRIPT" \
  "$ROOT/bin/wk" cmd probe 'confirm composer' --wait 0 2>&1)
[[ "$output" == *'submission confirmed after Enter retry: input is empty'* ]] || {
  printf 'FAIL: missing immediate Enter retry confirmation\n%s\n' "$output" >&2; exit 1;
}
[[ "$(<"$STATE")" = "empty" ]] || { echo 'FAIL: composer was not empty' >&2; exit 1; }

# A nonmatching line is ambiguous: it may be a Claude suggestion or a user
# racing wk. It must be warned about, never cleared by this call, and (since
# the transcript did receive the text here, via FAKE_MODE=other's first-stuff
# write) reported as a failure rather than a silent "sent+delivered" - an
# ambiguous post-send composer is not proof of delivery.
printf 'empty\n' > "$STATE"
: > "$TEXT"
: > "$TRANSCRIPT"
: > "$STATE.count"
output_other=$(HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" WK_CONF_DIR="$HOME_DIR/.config/sc" \
  FAKE_STATE="$STATE" FAKE_TEXT="$TEXT" FAKE_TRANSCRIPT="$TRANSCRIPT" FAKE_MODE=other \
  "$ROOT/bin/wk" cmd probe 'confirm composer' --wait 0 2>&1) && other_rc=0 || other_rc=$?
[ "$other_rc" -eq 1 ] || { printf 'FAIL: ambiguous composer did not exit 1 (rc=%s)\n%s\n' "$other_rc" "$output_other" >&2; exit 1; }
[[ "$output_other" == *'it may be a prompt suggestion or concurrent user input, so it was left unchanged'* ]] || {
  printf 'FAIL: missing ambiguous-composer warning\n%s\n' "$output_other" >&2; exit 1;
}
[[ "$output_other" == *'FAILED: '*'未送信扱い'* ]] || {
  printf 'FAIL: missing unsent-after-delivery failure report\n%s\n' "$output_other" >&2; exit 1;
}
[[ "$(<"$STATE")" = "other" ]] || { echo 'FAIL: nonmatching composer was changed' >&2; exit 1; }
printf 'PASS 2 tests\n'
