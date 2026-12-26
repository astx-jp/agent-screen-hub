#!/bin/bash
# Mock-only tests: wk kill dismisses the feedback-draft panel before /exit, never sends
# '1'/'2' (send), answers the "Turn off" prompt with '0' by default and Esc only with WK_FEEDBACK_KEEP=1.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-kill-fb.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT INT TERM
mkdir -p "$TMP/home/.config/sc" "$TMP/bin"
printf '#!/bin/bash\nexit 0\n' > "$TMP/bin/sleep"; chmod +x "$TMP/bin/sleep"

FAKE="$TMP/fake-screen"
cat > "$FAKE" <<'SH'
#!/bin/bash
# State: $FB_DIR/{alive,queue,mode}. mode=panel|confirm|none. Keys are logged to $FB_DIR/keys.
D="$FB_DIR"
if [ "${1:-}" = "-ls" ]; then
  [ "$(<"$D/alive")" = 1 ] && printf 'There is a screen on:\n\t123.wk-demo\t(Detached)\n'
  exit 0
fi
shift 2   # -S id
[ "${1:-}" = "-p" ] && shift 2
cmd="$2"; [ "$1" = -X ] || exit 0
mode=$(<"$D/mode"); q=$(<"$D/queue")
case "$cmd" in
  hardcopy)
    case "$mode" in
      panel) printf '✻ Bug report drafted: x\n1 to review · 2 to send · 0 to dismiss · +%s more queued\n · %s feedback drafts\n' "$((q-1))" "$q" > "$3" ;;
      confirm) printf 'Turn off Claude-drafted feedback?\n0 to turn off · Esc to keep\n' > "$3" ;;
      *) printf '────────────────\n❯\302\240%s\n────────────────\n' "$(cat "$D/pasted" 2>/dev/null)" > "$3" ;;
    esac ;;
  stuff)
    k="$3"; printf '%q\n' "$k" >> "$D/keys"
    if [ "$mode" = panel ] && [ "$k" = 0 ]; then echo confirm > "$D/mode"
    elif [ "$mode" = confirm ]; then
      if [ "$k" = 0 ]; then echo none > "$D/mode"; echo 0 > "$D/queue"
      else q=$((q-1)); echo "$q" > "$D/queue"; [ "$q" -gt 0 ] && echo panel > "$D/mode" || echo none > "$D/mode"; fi
    elif [ "$mode" = none ] && [ "$k" = $'\r' ] && grep -q '^/exit$' "$D/pasted" 2>/dev/null; then echo 0 > "$D/alive"
    fi ;;
  readreg) cp "$4" "$D/pasted" ;;
  quit) echo 0 > "$D/alive" ;;
esac
exit 0
SH
chmod +x "$FAKE"
fail() { echo "FAIL: $*" >&2; exit 1; }
run() { # $1=queue count; extra env via caller
  export FB_DIR="$TMP/fb"; rm -rf "$FB_DIR"; mkdir -p "$FB_DIR"
  echo 1 > "$FB_DIR/alive"; echo "$1" > "$FB_DIR/queue"; [ "$1" -gt 0 ] && echo panel > "$FB_DIR/mode" || echo none > "$FB_DIR/mode"
  HOME="$TMP/home" WK_SCREEN="$FAKE" PATH="$TMP/bin:$PATH" WK_FEEDBACK_DISMISS_MAX="${MAXN:-10}" \
    "$ROOT/bin/wk" kill demo > "$TMP/out" 2> "$TMP/err" || true
}

# 1) 3 queued drafts, default: '0' for panel, then '0' turns the feature off (queue cleared).
run 3
[ "$(<"$FB_DIR/alive")" = 0 ] || { cat "$TMP/out" "$TMP/err" >&2; fail "session not exited after dismissing panels"; }
grep -q 'soft-killed' "$TMP/out" || fail "soft kill not reported"
grep -q 'feedback下書きダイアログを 2 回処理' "$TMP/out" || { cat "$TMP/out" >&2; fail "summary line missing/wrong"; }
grep -qxE '1|2' "$FB_DIR/keys" && fail "sent 1 or 2 (review/send) key"
[ "$(grep -cx '0' "$FB_DIR/keys")" = 2 ] || fail "default: expected 0 for panel and 0 for turn-off"

# 2) WK_FEEDBACK_KEEP=1: Esc keeps the feature, so each queued draft needs 0 + Esc.
export WK_FEEDBACK_KEEP=1; run 3; unset WK_FEEDBACK_KEEP
[ "$(<"$FB_DIR/alive")" = 0 ] || fail "keep: session not exited"
grep -qxE '1|2' "$FB_DIR/keys" && fail "keep mode sent 1 or 2"
[ "$(grep -cx '0' "$FB_DIR/keys")" = 3 ] || fail "keep: 0 only for the panels"
[ "$(grep -cF "\$'\\E'" "$FB_DIR/keys")" = 3 ] || fail "keep: Esc not used for Turn-off prompt"

# 3) No panel: nothing extra is sent or printed.
run 0
grep -q 'feedback' "$TMP/out" && fail "printed feedback line without a panel"
grep -q '^SKIP ' "$TMP/err" && fail "kill invoked the RC archiver without opt-in"
[ "$(grep -cvF "\$'\\r'" "$FB_DIR/keys" || true)" = 0 ] || fail "extra keys sent without panel"

# 4) Upper bound: stops after MAXN handlings even if the panel never clears.
WK_RC_ARCHIVE=1 WK_FEEDBACK_KEEP=1 MAXN=2 run 9
grep -q 'feedback下書きダイアログを 2 回処理' "$TMP/out" || { cat "$TMP/out" >&2; fail "bound not enforced"; }
grep -q '^SKIP demo ' "$TMP/err" || fail "kill did not invoke the RC archiver after opt-in"
echo "PASS: test_wk_kill_feedback"
