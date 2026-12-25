#!/bin/bash
# Mock-only regressions for SID-directory selection and explicit archive exits.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# /tmp 既定を使わず wk の scratchpad 配下に作る。
. "$ROOT/bin/wk-common.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/wk-restart-archive.XXXXXX")"
# wk が作る scratchpad も実環境へ漏らさずテスト用 TMP 内に閉じる。
export WK_SCRATCH_ROOT="$TMP/scratch"
trap 'rm -rf "$TMP"' EXIT INT TERM

HOME_DIR="$TMP/home"
ACTUAL_DIR="$TMP/actual-project"
INFERRED_DIR="$TMP/session"
SID_DIR="$HOME_DIR/.local/share/wk-spawn/sid"
CONFIG="$TMP/projects.conf"
mkdir -p "$ACTUAL_DIR" "$INFERRED_DIR" "$SID_DIR"
ACTUAL_DIR="$(cd "$ACTUAL_DIR" && pwd -P)"
INFERRED_DIR="$(cd "$INFERRED_DIR" && pwd -P)"
printf 'session|%s|claude\n' "$INFERRED_DIR" > "$CONFIG"

encoded_dir() {
  wk_encode_project_key "$1"
}

seed_transcript() {
  local dir="$1" sid="$2" encoded
  encoded="$(encoded_dir "$dir")"
  mkdir -p "$HOME_DIR/.claude/projects/$encoded"
  printf '{"type":"agent-name","agentName":"session403"}\n' > "$HOME_DIR/.claude/projects/$encoded/$sid.jsonl"
}

FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  if [ "$(<"$FAKE_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\n\t123.wk-%s\t(Detached)\n1 Socket in /tmp.\n' "${FAKE_SCREEN_NAME:-session403}"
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
# composer本文を状態ファイル(FAKE_COMPOSER_BUF)へ永続化し、wk_confirm_draft_is_suggestion
# が行う「1文字stuff -> hardcopy -> backspace(DEL=0x7f)」の試し打ちを模擬できるようにする
# (2026-09-30、視覚的推測から確定判別への置き換えに追従)。FAKE_COMPOSER=input のときだけ
# 本物の下書き "suggested next prompt" で初期化される想定(テスト側がbufを用意する)。
case "$action" in
  redisplay|readreg|paste) exit 0 ;;
  hardcopy)
    output="${!#}"
    content=""
    [ -n "${FAKE_COMPOSER_BUF:-}" ] && [ -f "$FAKE_COMPOSER_BUF" ] && content="$(cat "$FAKE_COMPOSER_BUF")"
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
        # 実機と同じくCtrl+Cだけがセッション終了を模擬する。試し打ちの1文字/DELでは
        # セッションを終了させない。
        printf '0\n' > "$FAKE_ALIVE"
        ;;
      $'\177')
        if [ -n "${FAKE_COMPOSER_BUF:-}" ]; then
          content=""
          [ -f "$FAKE_COMPOSER_BUF" ] && content="$(cat "$FAKE_COMPOSER_BUF")"
          printf '%s' "${content%?}" > "$FAKE_COMPOSER_BUF"
        fi
        ;;
      *)
        if [ -n "${FAKE_COMPOSER_BUF:-}" ]; then
          content=""
          [ -f "$FAKE_COMPOSER_BUF" ] && content="$(cat "$FAKE_COMPOSER_BUF")"
          printf '%s%s' "$content" "$payload" > "$FAKE_COMPOSER_BUF"
        fi
        ;;
    esac
    ;;
  quit) printf '0\n' > "$FAKE_ALIVE" ;;
esac
SH
chmod +x "$FAKE_SCREEN"
FAKE_REQ_DIR="$TMP/fake-bin"
mkdir -p "$FAKE_REQ_DIR"
cat > "$FAKE_REQ_DIR/sc-req" <<'SH'
#!/bin/bash
set -euo pipefail
[ "${WK_LIFECYCLE_LOCK_HELD:-}" = 1 ]
printf '%s\n' "$*" > "$WK_REQ_ARGS"
SH
chmod +x "$FAKE_REQ_DIR/sc-req"

name="session403"
sid="11111111-1111-4111-8111-111111111111"
seed_transcript "$ACTUAL_DIR" "$sid"
printf '%s\t%s\t-\tlaunch\n' "$sid" "$ACTUAL_DIR" > "$SID_DIR/$name.sid"
printf '0\n' > "$TMP/alive"

# A name beginning with a configured project must still use the durable launch
# cwd. The fake wk-req proves restart receives the actual directory.
HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONFIG" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" \
  WK_REQ_ARGS="$TMP/restart-args" PATH="$FAKE_REQ_DIR:$PATH" \
  "$ROOT/bin/wk" restart "$name" > "$TMP/restart.out" 2> "$TMP/restart.err" || {
    cat "$TMP/restart.out" "$TMP/restart.err" >&2; exit 1;
  }
grep -Fqx -- "$name --exact-name --resume $sid --agent claude $ACTUAL_DIR" "$TMP/restart-args" || {
  echo "FAIL: restart did not prefer SID launch directory" >&2; exit 1;
}
[ ! -s "$TMP/restart.err" ] || { echo "FAIL: restart wrote unexpected stderr" >&2; exit 1; }

# sessions must select the same durable directory before projects.conf's session
# alias. Its header is sufficient: the fixture transcript contains no title.
HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONFIG" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" \
  "$ROOT/bin/wk" sessions "$name" --all > "$TMP/sessions.out" 2> "$TMP/sessions.err"
grep -Fq "sessions in $ACTUAL_DIR" "$TMP/sessions.out" || {
  echo "FAIL: sessions did not prefer SID launch directory" >&2; exit 1;
}
[ ! -s "$TMP/sessions.err" ] || { echo "FAIL: sessions wrote unexpected stderr" >&2; exit 1; }

# With no durable state, the old name-derived path remains available but is
# explicitly reported so it cannot masquerade as the recorded launch cwd.
rm "$SID_DIR/$name.sid"
seed_transcript "$INFERRED_DIR" "$sid"
HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONFIG" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" \
  "$ROOT/bin/wk" sessions "$name" --all > "$TMP/fallback.out" 2> "$TMP/fallback.err"
grep -Fq 'sid state has no usable launch directory; using name-derived directory' "$TMP/fallback.err" || {
  echo "FAIL: name-derived directory fallback was not disclosed" >&2; exit 1;
}

# Archive fixtures use an input-looking composer that survives a probe keystroke
# (type '.' then DEL) unchanged apart from the appended/removed character, i.e. a
# real draft rather than a prompt-suggestion overlay. wk_confirm_draft_is_suggestion
# must therefore confirm it as a real draft and ordinary --apply must leave the
# screen alive and return the concrete wk cmd refusal plus --no-summary advice.
archive_name="archive403"
archive_sid="22222222-2222-4222-8222-222222222222"
archive_dir="$TMP/archive-project"
mkdir -p "$archive_dir"
archive_dir="$(cd "$archive_dir" && pwd -P)"
archive_encoded="$(encoded_dir "$archive_dir")"
mkdir -p "$HOME_DIR/.claude/projects/$archive_encoded"
printf '{"type":"agent-name","agentName":"archive403"}\n' > "$HOME_DIR/.claude/projects/$archive_encoded/$archive_sid.jsonl"
printf '%s\t%s\t-\tlaunch\n' "$archive_sid" "$archive_dir" > "$SID_DIR/$archive_name.sid"
printf '1\n' > "$TMP/alive"
FAKE_COMPOSER_BUF="$TMP/composer-buf"
printf 'suggested next prompt' > "$FAKE_COMPOSER_BUF"
if HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONFIG" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" FAKE_SCREEN_NAME="$archive_name" FAKE_COMPOSER=input FAKE_COMPOSER_BUF="$FAKE_COMPOSER_BUF" \
  "$ROOT/bin/wk" archive --apply "$archive_name" > "$TMP/archive-fail.out" 2> "$TMP/archive-fail.err"; then
  echo "FAIL: archive accepted a real draft composer" >&2; exit 1
fi
[ "$(<"$FAKE_COMPOSER_BUF")" = "suggested next prompt" ] || {
  echo "FAIL: draft probe did not restore the real draft text intact" >&2; exit 1;
}
grep -Fq 'REFUSED: 他の下書き/キューが存在する可能性があるため注入を見送りました' "$TMP/archive-fail.out" || {
  echo "FAIL: archive did not preserve wk cmd failure reason" >&2; exit 1;
}
grep -Fq "sc archive --apply --no-summary $archive_name" "$TMP/archive-fail.out" || {
  echo "FAIL: archive did not explain --no-summary recovery" >&2; exit 1;
}
[ "$(<"$TMP/alive")" = 1 ] || { echo "FAIL: failed archive stopped the session" >&2; exit 1; }

# The explicit opt-in stores an unavailable-summary marker and stops this named
# mock session without sending a summary request.
HOME="$HOME_DIR" WK_PROJECTS_CONF="$CONFIG" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" FAKE_SCREEN_NAME="$archive_name" FAKE_COMPOSER=input \
  "$ROOT/bin/wk" archive --apply --no-summary "$archive_name" > "$TMP/archive-no-summary.out" 2> "$TMP/archive-no-summary.err"
grep -Fq "ARCHIVED $archive_name" "$TMP/archive-no-summary.out" || {
  echo "FAIL: --no-summary did not archive the explicit session" >&2; exit 1;
}
[ "$(<"$TMP/alive")" = 0 ] || { echo "FAIL: --no-summary did not stop the session" >&2; exit 1; }
grep -Fq 'summary unavailable: summary intentionally skipped (--no-summary)' \
  "$HOME_DIR/.local/share/wk-spawn/archive/$archive_name.md" || {
  echo "FAIL: --no-summary archive record lacks its explicit marker" >&2; exit 1;
}
if HOME="$HOME_DIR" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" \
  "$ROOT/bin/wk" archive --apply --no-summary > "$TMP/no-name.out" 2> "$TMP/no-name.err"; then
  echo "FAIL: --no-summary accepted an unnamed archive apply" >&2; exit 1
fi
grep -Fq -- '--no-summary requires an explicit session name' "$TMP/no-name.err" || {
  echo "FAIL: unnamed --no-summary error was unclear" >&2; exit 1;
}

printf 'PASS 5 tests\n'
