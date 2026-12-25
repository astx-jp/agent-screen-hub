#!/bin/bash
# Mock-only regression: wk clear-draft must not report FAILED when the
# session ends (e.g. a concurrent /exit) right after its clearing keystrokes
# are sent; the goal ("no problematic draft left behind") is already met.
set -euo pipefail
# Never source the caller's sc.conf: it can replace the fake screen with the real one.
unset SC_CONF_FILE WK_CONF_DIR

# See test_wk_force.sh for why this must be neutralized: a wk-managed session
# (this script may itself be running inside one) can already export
# WK_PROJECTS_CONF, which silently overrides every WK_CONF_DIR="$HOME_DIR/..."
# below.
WK_PROJECTS_CONF=""

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-cleardraft-ended.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
export WK_TMP_DIR="$TMP/wk"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
STATE="$TMP/state"
mkdir -p "$HOME_DIR/.config/sc" "$PROJECT"
printf 'probe|%s|claude\n' "$PROJECT" > "$HOME_DIR/.config/sc/projects.conf"
printf 'draft\n' > "$STATE"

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
      draft) printf '──── test ────\n❯\302\240a draft to clear\n────────────────\n' > "$output" ;;
      empty) printf '──── test ────\n❯\302\240\n────────────────\n' > "$output" ;;
    esac
    ;;
  stuff)
    # clear-draft only ever stuffs Escape bytes. The first one lands right as
    # the session exits (e.g. a concurrent /exit elsewhere), simulating the
    # exact timing wk cmd's own exit-confirmation bug hit.
    printf 'ended\n' > "$FAKE_STATE"
    ;;
esac
SH
chmod +x "$FAKE_SCREEN"

output=$(HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" WK_CONF_DIR="$HOME_DIR/.config/sc" \
  FAKE_STATE="$STATE" \
  "$ROOT/bin/wk" clear-draft probe 2>&1) && rc=0 || rc=$?
[ "$rc" -eq 0 ] || {
  printf 'FAIL: clear-draft reported failure after the session ended (rc=%s)\n%s\n' "$rc" "$output" >&2
  exit 1
}
[[ "$output" != *'FAILED'* ]] || {
  printf 'FAIL: output still contains a FAILED line\n%s\n' "$output" >&2
  exit 1
}
[[ "$output" == *'cleared'* ]] || {
  printf 'FAIL: missing a cleared/success line\n%s\n' "$output" >&2
  exit 1
}
printf 'PASS 1 test\n'
