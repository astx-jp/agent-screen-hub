#!/bin/bash
# Mock-only regression for wk_confirm_draft_is_suggestion's determinate probe
# (type '.' -> compare -> DEL). tests/test_wk_restart_archive.sh already covers
# a genuine unsent draft (probe rc=1, REFUSED). This file covers the other two
# outcomes that never got a decisive test:
#   - a prompt-suggestion overlay (probe rc=0) must be confirmed and the real
#     text must actually reach paste/Enter/transcript delivery, not just avoid
#     REFUSED.
#   - a probe result matching neither pattern (rc=2, inconclusive) must refuse
#     and log via wk_log_unconfirmed_cmd, without ever pasting anything.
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
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cmd-draft-probe.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
# wk が作る scratchpad も実環境へ漏らさずテスト用 TMP 内に閉じる。
export WK_SCRATCH_ROOT="$TMP/scratch"
export WK_TMP_DIR="$TMP/wk"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
mkdir -p "$HOME_DIR/.config/sc" "$PROJECT"
PROJECT="$(cd "$PROJECT" && pwd -P)"
printf 'probe|%s|claude\n' "$PROJECT" > "$HOME_DIR/.config/sc/projects.conf"
ENC="-${PROJECT#/}"; ENC=${ENC//\//-}
PDIR="$HOME_DIR/.claude/projects/$ENC"
mkdir -p "$PDIR"
TRANSCRIPT="$PDIR/session.jsonl"
: > "$TRANSCRIPT"

STATE_DIR="$TMP/state"
mkdir -p "$STATE_DIR"
COMPOSER_BUF="$TMP/composer-buf"
TEXT_CAPTURE="$TMP/pasted-text"
ALIVE="$TMP/alive"
printf '1\n' > "$ALIVE"
: > "$COMPOSER_BUF"
: > "$TEXT_CAPTURE"

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  if [ "$(<"$FAKE_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\n\t123.wk-probe\t(Detached)\n1 Socket in /tmp.\n'
  else
    printf 'No Sockets found in /tmp.\n'
  fi
  exit 0
fi
action=""
seen=""
for arg in "$@"; do
  [ "$seen" = 1 ] && { action="$arg"; break; }
  [ "$arg" = "-X" ] && seen=1
done
case "$action" in
  redisplay) exit 0 ;;
  readreg)
    cp "${!#}" "$FAKE_TEXT_CAPTURE" 2>/dev/null || true
    ;;
  paste) exit 0 ;;
  hardcopy)
    output="${!#}"
    content=""
    if [ -n "${FAKE_COMPOSER_STATIC:-}" ]; then
      content="$FAKE_COMPOSER_STATIC"
    elif [ -f "$FAKE_COMPOSER_BUF" ]; then
      content="$(cat "$FAKE_COMPOSER_BUF")"
    fi
    if [ -n "$content" ]; then
      printf '──── test ────\n❯\302\240%s\n────────────────\n' "$content" > "$output"
    else
      printf '──── test ────\n❯\302\240\n────────────────\n' > "$output"
    fi
    ;;
  stuff)
    payload="${!#}"
    case "$payload" in
      $'\003')
        # Only Ctrl+C ends the session, never the probe's plain keystrokes.
        printf '0\n' > "$FAKE_ALIVE"
        ;;
      $'\177')
        content=""; [ -f "$FAKE_COMPOSER_BUF" ] && content="$(cat "$FAKE_COMPOSER_BUF")"
        printf '%s' "${content%?}" > "$FAKE_COMPOSER_BUF"
        ;;
      $'\r')
        # Enter submits: composer empties and, if real text was pasted, it
        # reaches the transcript -- proof wk cmd actually completed the send.
        : > "$FAKE_COMPOSER_BUF"
        if [ -s "$FAKE_TEXT_CAPTURE" ]; then
          python3 - "$FAKE_TEXT_CAPTURE" "$FAKE_TRANSCRIPT" <<'PY'
import json, sys
text = open(sys.argv[1], encoding="utf-8").read()
with open(sys.argv[2], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"type": "user", "message": {"content": text}}) + "\n")
PY
        fi
        ;;
      *)
        if [ -z "${FAKE_COMPOSER_STATIC:-}" ]; then
          content=""; [ -f "$FAKE_COMPOSER_BUF" ] && content="$(cat "$FAKE_COMPOSER_BUF")"
          if [ "${FAKE_COMPOSER_MODE:-append}" = collapse ]; then
            # Simulates Claude Code's prompt-suggestion overlay: it is a
            # display, not real buffer content, so one keystroke replaces it
            # outright instead of appending after it.
            printf '%s' "$payload" > "$FAKE_COMPOSER_BUF"
          else
            printf '%s%s' "$content" "$payload" > "$FAKE_COMPOSER_BUF"
          fi
        fi
        ;;
    esac
    ;;
  quit) printf '0\n' > "$FAKE_ALIVE" ;;
esac
SH
chmod +x "$FAKE_SCREEN"

run_cmd() {
  # WK_PROJECTS_CONF is set explicitly (not via WK_CONF_DIR) so this test does
  # not silently fall back to a real, already-exported WK_PROJECTS_CONF.
  HOME="$HOME_DIR" WK_PROJECTS_CONF="$HOME_DIR/.config/sc/projects.conf" WK_SCREEN="$FAKE_SCREEN" \
    FAKE_ALIVE="$ALIVE" FAKE_COMPOSER_BUF="$COMPOSER_BUF" FAKE_TEXT_CAPTURE="$TEXT_CAPTURE" \
    FAKE_TRANSCRIPT="$TRANSCRIPT" WK_STATE_DIR="$STATE_DIR" \
    "$@"
}

# --- Case 1: prompt-suggestion overlay (probe confirms rc=0). wk cmd must not
# just skip REFUSED -- it must actually reach paste/Enter and the text must be
# delivered into the transcript. ---
printf 'ghost suggested next prompt' > "$COMPOSER_BUF"
: > "$TEXT_CAPTURE"
: > "$TRANSCRIPT"
out1=$(run_cmd env FAKE_COMPOSER_MODE=collapse FAKE_COMPOSER_STATIC='' \
  "$ROOT/bin/wk" cmd probe 'hello from suggestion case' --wait 0 2>&1) || {
  printf 'FAIL: suggestion-case wk cmd exited nonzero\n%s\n' "$out1" >&2; exit 1;
}
[[ "$out1" != *REFUSED* ]] || {
  printf 'FAIL: a confirmed prompt-suggestion overlay was refused\n%s\n' "$out1" >&2; exit 1;
}
[[ "$out1" == *"confirmed as a prompt-suggestion display"* ]] || {
  printf 'FAIL: missing suggestion-confirmed message\n%s\n' "$out1" >&2; exit 1;
}
grep -Fq 'hello from suggestion case' "$TEXT_CAPTURE" || {
  echo "FAIL: wk cmd never reached paste with the real text" >&2; exit 1;
}
grep -Fq 'hello from suggestion case' "$TRANSCRIPT" || {
  echo "FAIL: sent text never reached the transcript (send path did not complete)" >&2; exit 1;
}

# --- Case 2: the probe result matches neither the suggestion pattern nor the
# real-draft pattern (composer text is frozen/unrelated after the keystroke) --
# inconclusive (rc=2) must refuse, log it, and never paste anything. ---
: > "$COMPOSER_BUF"
: > "$TEXT_CAPTURE"
: > "$TRANSCRIPT"
set +e
out2=$(run_cmd env FAKE_COMPOSER_STATIC='unrelated ghost text that never changes' \
  "$ROOT/bin/wk" cmd probe 'should never be sent' --wait 0 2>&1)
status2=$?
set -e
[ "$status2" -ne 0 ] || {
  printf 'FAIL: inconclusive probe was accepted\n%s\n' "$out2" >&2; exit 1;
}
[[ "$out2" == *REFUSED* ]] || {
  printf 'FAIL: inconclusive probe did not refuse\n%s\n' "$out2" >&2; exit 1;
}
[[ "$out2" == *"確定できませんでした"* ]] || {
  printf 'FAIL: missing inconclusive-probe wording\n%s\n' "$out2" >&2; exit 1;
}
[ ! -s "$TEXT_CAPTURE" ] || { echo "FAIL: inconclusive probe still pasted text" >&2; exit 1; }
grep -Fq 'draft_probe_inconclusive' "$STATE_DIR/wk-cmd-unconfirmed.log" || {
  echo "FAIL: inconclusive probe was not logged via wk_log_unconfirmed_cmd" >&2; exit 1;
}

printf 'PASS 2 tests\n'
