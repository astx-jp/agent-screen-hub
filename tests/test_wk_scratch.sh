#!/bin/bash
# Mock-only regressions for wk's temp area and the Claude scratchpad instruction
# (no real screen; every path lives under the test directory).
set -euo pipefail
# Never source the caller's sc.conf: it can replace the fake screen with the real one.
unset SC_CONF_FILE WK_CONF_DIR

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-$HOME/.cache}/wk-scratch.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT INT TERM
pass_count=0
fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { pass_count=$((pass_count + 1)); }
mode_of() { stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1"; }

# 1. wk scripts must not hard-code host /tmp paths or default-location mktemp.
#    Allowed: cwd normalization in wk-common.sh, container-internal hardcopy paths in
#    wk-docker, and the instruction text telling child sessions not to use /tmp.
leftover=$(cd "$ROOT" && grep -snE "[\"' (=]/tmp([/\"' ]|$)" bin/* hooks/* |
  grep -vE '^[^:]+:[0-9]+:[[:space:]]*#' |
  grep -vF '/tmp/*|/var/*)' |
  grep -vF 'local dump_file="/tmp/wk-docker-' |
  grep -vF '/tmp 直下などに置かず' |
  grep -vF '/tmp を' || true)
[ -z "$leftover" ] || fail "host /tmp literal remains:
$leftover"
default_mktemp=$(cd "$ROOT" && grep -snE 'mktemp( -d)? *\)|mktemp -t|tempfile\.(mkstemp|mkdtemp|NamedTemporaryFile|TemporaryDirectory)\([^)]*\)' bin/* hooks/* |
  grep -v 'dir=' || true)
[ -z "$default_mktemp" ] || fail "mktemp without an explicit wk directory:
$default_mktemp"
pass

# 2. wk_tmp_dir: WK_TMP_DIR wins; else the caller's scratchpad/wk; else <root>/wk. 0700.
CT="$TMP/claude-root"
caller_sid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
(
  unset WK_TMP_DIR
  export WK_CLAUDE_TMP_ROOT="$CT" CLAUDE_CODE_SESSION_ID="$caller_sid"
  . "$ROOT/bin/wk-common.sh"
  [ "$(wk_tmp_dir)" = "$CT/wk" ] || { echo "no-scratchpad fallback: $(wk_tmp_dir)" >&2; exit 1; }
  f=$(wk_mktemp wk-unit) || exit 1
  case "$f" in "$CT/wk/wk-unit."*) ;; *) echo "unexpected path $f" >&2; exit 1;; esac
  [ "$(mode_of "$CT/wk")" = 700 ] || { echo "wk dir not 0700" >&2; exit 1; }
  mkdir -p "$CT/-some-project/$caller_sid/scratchpad"
  [ "$(wk_tmp_dir)" = "$CT/-some-project/$caller_sid/scratchpad/wk" ] || { echo "caller scratchpad not used: $(wk_tmp_dir)" >&2; exit 1; }
  d=$(wk_mktemp_d wk-unitdir) || exit 1
  case "$d" in "$CT/-some-project/$caller_sid/scratchpad/wk/wk-unitdir."*) ;; *) echo "unexpected dir $d" >&2; exit 1;; esac
  CLAUDE_CODE_SESSION_ID="not-a-uuid"
  [ "$(wk_tmp_dir)" = "$CT/wk" ] || { echo "non-uuid sid was trusted" >&2; exit 1; }
  WK_TMP_DIR="$TMP/explicit"
  [ "$(wk_tmp_dir)" = "$TMP/explicit" ] || { echo "WK_TMP_DIR not preferred" >&2; exit 1; }
) || fail "wk_tmp_dir selection"
pass

# Fake screen: records the launch command, otherwise behaves like test_wk_restart_archive.sh.
FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  if [ "$(<"$FAKE_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\n\t%s.wk-%s\t(Detached)\n1 Socket in /run.\n' "$FAKE_SCREEN_PID" "$FAKE_SCREEN_NAME"
  else
    printf 'No Sockets found.\n'
  fi
  exit 0
fi
for arg in "$@"; do
  if [ "$arg" = "-dmS" ]; then
    printf '%s' "${!#}" > "$FAKE_LAUNCH"
    exit 0
  fi
done
seen=""; action=""
for arg in "$@"; do
  [ "$seen" = 1 ] && { action="$arg"; break; }
  [ "$arg" = "-X" ] && seen=1
done
case "$action" in
  hardcopy) printf '──── test ────\n❯\302\240\n────────────────\n' > "${!#}" ;;
  quit) printf '0\n' > "$FAKE_ALIVE" ;;
esac
exit 0
SH
chmod +x "$FAKE_SCREEN"

# Fake claude: dumps env and the appended prompt when the recorded command is replayed.
FAKE_CLAUDE="$TMP/fake-claude"
cat > "$FAKE_CLAUDE" <<'SH'
#!/bin/bash
{
  printf 'TMPDIR=%s\nTMP=%s\nTEMP=%s\nWK_SCRATCH=%s\nCLAUDE_CODE_TMPDIR=%s\n' "${TMPDIR:-}" "${TMP:-}" "${TEMP:-}" "${WK_SCRATCH:-}" "${CLAUDE_CODE_TMPDIR:-}"
  while [ "$#" -gt 0 ]; do
    [ "$1" = "--append-system-prompt" ] && printf 'PROMPT=%s\n' "$2"
    shift
  done
} > "$FAKE_DUMP"
SH
chmod +x "$FAKE_CLAUDE"

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
mkdir -p "$HOME_DIR" "$PROJECT"
PROJECT="$(cd "$PROJECT" && pwd -P)"
SPAWN="$TMP/spawn"
name="scrtest1"
printf '0\n' > "$TMP/alive"
# 偽 screen の server pid。123 のような固定値は実機で別プロセス(例: Claude Helper)に
# 当たることがあり、wk kill --hard がその実プロセスを「残存」と判定して失敗するうえ、
# その子孫を kill 対象にしかねない。終了を待ち済みの pid を使い、確実に存在しない値にする。
sleep 0 & FAKE_SCREEN_PID=$!
wait "$FAKE_SCREEN_PID"
export FAKE_SCREEN_PID

# Every wk-owned location (HOME, spawn base, status, temp root, codex state) is below $TMP.
run_wk() {
  HOME="$HOME_DIR" WK_SPAWN_BASE="$SPAWN" WK_STATE_DIR="$SPAWN/status" WK_CLAUDE_TMP_ROOT="$CT" \
    WK_CODEX_STATE_DIR="$SPAWN/codex" WK_LINEAGE_FILE="$TMP/lineage.json" \
    WK_PROJECTS_CONF="$TMP/none.conf" WK_SCREEN="$FAKE_SCREEN" WK_CLAUDE_BIN="$FAKE_CLAUDE" \
    WK_STATE_HOOKS=0 WK_LAUNCH_TIMEOUT_SEC=1 WK_LAUNCH_POLL_INTERVAL_SEC=0.1 WK_SKIP_CODEX=1 \
    WK_SCRATCH_CLEANUP="${CLEANUP_SWITCH:-1}" WK_SCRATCH_CLEANUP_INTERVAL=0 \
    FAKE_ALIVE="$TMP/alive" FAKE_SCREEN_NAME="$name" FAKE_LAUNCH="$TMP/launch" \
    "$ROOT/bin/wk" "$@"
}

# 3. Claude launch passes no temp location (CLAUDE_CODE_TMPDIR/TMPDIR/TMP/TEMP/WK_SCRATCH),
#    even when the caller has CLAUDE_CODE_TMPDIR/WK_SCRATCH, and appends the scratchpad text.
#    The fake screen never starts a process, so wk new reports a launch failure afterwards.
rm -f "$TMP/launch"
CLAUDE_CODE_TMPDIR="$TMP/leak" WK_SCRATCH="$TMP/leak" run_wk new "$name" "$PROJECT" > "$TMP/new.out" 2> "$TMP/new.err" || true
[ -s "$TMP/launch" ] || fail "wk new did not reach the screen launch: $(cat "$TMP/new.err")"
grep -Fq -- '--append-system-prompt' "$TMP/launch" || fail "launch lacks --append-system-prompt"
for var in CLAUDE_CODE_TMPDIR= TMPDIR= WK_SCRATCH= ' TMP=' ' TEMP='; do
  case "$(<"$TMP/launch")" in *"$var"*) fail "launch command sets $var";; esac
done
# Replay the recorded command string exactly as screen would hand it to bash -lc.
FAKE_DUMP="$TMP/dump" TMPDIR="$TMP/outer-tmp/" CLAUDE_CODE_TMPDIR="$TMP/leak" WK_SCRATCH="$TMP/leak" \
  bash -c "$(<"$TMP/launch")" || fail "recorded launch command did not run"
grep -Fqx "CLAUDE_CODE_TMPDIR=" "$TMP/dump" || fail "CLAUDE_CODE_TMPDIR leaked: $(cat "$TMP/dump")"
grep -Fqx "WK_SCRATCH=" "$TMP/dump" || fail "WK_SCRATCH leaked"
grep -Fqx "TMPDIR=$TMP/outer-tmp/" "$TMP/dump" || fail "launch overrode TMPDIR: $(cat "$TMP/dump")"
grep -Fqx "PROMPT=一時ファイル・作業用ファイルは /tmp 直下などに置かず、システムプロンプトの Environment に示されたこのセッション専用の scratchpad ディレクトリを使うこと。mktemp を使うときは -p でその scratchpad を指定する。成果物として残すものはリポジトリ等の本来の場所へ書く。" "$TMP/dump" \
  || fail "prompt text differs: $(cat "$TMP/dump")"
[ ! -e "$SPAWN/scratch" ] && [ ! -e "$SPAWN/claude-tmp" ] || fail "launch created a legacy scratch location"
pass

# 4. kill creates or moves nothing for a Claude session.
mkdir -p "$CT/-proj/$caller_sid/scratchpad"
printf 'x\n' > "$CT/-proj/$caller_sid/scratchpad/f"
before=$(cd "$CT" && find . -not -path './wk*' | sort)
printf '1\n' > "$TMP/alive"
run_wk kill --hard "$name" > "$TMP/kill.out" 2>&1 || fail "kill failed: $(cat "$TMP/kill.out")"
after=$(cd "$CT" && find . -not -path './wk*' | sort)
[ "$before" = "$after" ] || fail "kill changed the temp root"
pass

# 5. wk new / wk archive run cleanup: only expired wk-made areas go; UUID areas and cc-socks stay.
old=202001010000
mkdir -p "$CT/-proj/gone-1.retired-20200101000000/scratchpad" "$CT/-proj/keep-1.retired-20990101000000/scratchpad" \
  "$CT/cc-socks" "$CT/wk"
find "$CT/-proj/gone-1.retired-20200101000000" "$CT/-proj/$caller_sid" "$CT/cc-socks" -exec touch -t "$old" {} +
printf 'x\n' > "$CT/wk/wk-old.ABC"; touch -t "$old" "$CT/wk/wk-old.ABC"
printf 'x\n' > "$CT/wk/wk-new.ABC"
wait_gone() { local i; for i in $(seq 1 100); do [ ! -e "$1" ] && return 0; sleep 0.1; done; return 1; }
# WK_SCRATCH_CLEANUP=0(テストハーネスの既定)なら wk archive は何も消さない。
CLEANUP_SWITCH=0 run_wk archive --list > "$TMP/archive.out" 2>&1 || true
sleep 1
[ -e "$CT/-proj/gone-1.retired-20200101000000" ] || fail "WK_SCRATCH_CLEANUP=0 did not stop cleanup"
run_wk archive --list > "$TMP/archive.out" 2>&1 || true
# cleanup は起動を待たせないよう切り離して走る。完了(期限切れの2件が消える)を待ってから検証する。
wait_gone "$CT/-proj/gone-1.retired-20200101000000" || true
wait_gone "$CT/wk/wk-old.ABC" || true
[ ! -e "$CT/-proj/gone-1.retired-20200101000000" ] || fail "expired retired area was not removed"
[ -d "$CT/-proj/keep-1.retired-20990101000000" ] || fail "fresh retired area was removed"
[ -f "$CT/-proj/$caller_sid/scratchpad/f" ] || fail "cleanup touched a Claude UUID area"
[ -d "$CT/cc-socks" ] || fail "cleanup touched cc-socks"
[ ! -e "$CT/wk/wk-old.ABC" ] || fail "expired wk temp file was not removed"
[ -e "$CT/wk/wk-new.ABC" ] || fail "fresh wk temp file was removed"
touch -t "$old" "$CT/-proj/keep-1.retired-20990101000000/scratchpad" "$CT/-proj/keep-1.retired-20990101000000"
run_wk new > /dev/null 2>&1 || true
wait_gone "$CT/-proj/keep-1.retired-20990101000000" || true
[ ! -e "$CT/-proj/keep-1.retired-20990101000000" ] || fail "wk new did not run cleanup"
pass

printf 'PASS %s tests\n' "$pass_count"
