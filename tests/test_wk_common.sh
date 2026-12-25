#!/bin/bash
# Lightweight unit/integration checks for wk-common.sh.  The screen sessions
# created here are unique and always quit from cleanup, including on failure.
set -euo pipefail
# Hermetic: wk sessions export WK_* (WK_PROJECTS_CONF, WK_SCREEN, ...); never inherit them.
while IFS= read -r _v; do
  # Keep only the sandbox driver's signed ps for child PID and argv lookups.
  if [[ "$_v" == WK_VERIFY_PS && -n "${TMPDIR:-}" && "${WK_VERIFY_PS:-}" == "$TMPDIR/tools/ps" ]]; then
    continue
  fi
  unset "$_v"
done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../bin/wk-common.sh
. "$ROOT/bin/wk-common.sh"

PFX="wk-"
LEGACY_PFX="rc-"
SCREEN="${WK_SCREEN:-$(wk_find_screen)}"
CLA=""
WK_PROJECTS_CONF=""
GH=""

[ -x "$SCREEN" ] || { echo "FAIL: screen binary not found" >&2; exit 1; }
[ -x /usr/sbin/lsof ] || { echo "FAIL: lsof not found" >&2; exit 1; }
[ -x "$ROOT/tests/fixtures/fake-claude.sh" ] || { echo "FAIL: fake claude fixture is not executable" >&2; exit 1; }

TEST_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agent-wk-test.XXXXXX")"
export WK_TMP_DIR="$TEST_TMP/wk-tmp"
cd "${TMPDIR:-/tmp}"
SCREENDIR="$(mktemp -d d.XXXXXX)"
export SCREENDIR
SID_SCREEN_DIR="$(mktemp -d s.XXXXXX)"
chmod 700 "$SCREENDIR" "$SID_SCREEN_DIR"
declare -a TEST_SESSIONS=()
TEST_SPAWNER_PID=""
TEST_COUNT=0

cleanup() {
  local session root descendants pid
  for session in "${TEST_SESSIONS[@]:-}"; do
    # 一部の窓は SID_SCREEN_DIR に隔離して作る。既定のソケットディレクトリが空だと
    # screen -ls が非 0 を返し set -e/pipefail で後片付けが止まるので、失敗は無視して両方を探す。
    root="$(test_session_root "$session" || true)"
    [ -n "$root" ] || root="$(SCREENDIR="$SID_SCREEN_DIR" test_session_root "$session" || true)"
    descendants=""
    [ -z "$root" ] || descendants="$(test_descendant_pids "$root")"
    "$SCREEN" -S "$session" -X quit >/dev/null 2>&1 || true
    SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "$session" -X quit >/dev/null 2>&1 || true
    while IFS= read -r pid; do
      [ -z "$pid" ] || kill "$pid" >/dev/null 2>&1 || true
    done <<< "$descendants"
  done
  if [ -n "$TEST_SPAWNER_PID" ]; then
    kill "$TEST_SPAWNER_PID" >/dev/null 2>&1 || true
    wait "$TEST_SPAWNER_PID" >/dev/null 2>&1 || true
  fi
  rm -rf "$SID_SCREEN_DIR" "$SCREENDIR"
  rm -rf "$TEST_TMP"
}
trap cleanup EXIT INT TERM

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

pass() {
  TEST_COUNT=$((TEST_COUNT + 1))
  printf 'ok %d - %s\n' "$TEST_COUNT" "$1"
}

assert_eq() {
  [ "$1" = "$2" ] || fail "expected '$2', got '$1'"
}

assert_reason() {
  [ "$WK_LAUNCH_VERIFY_REASON" = "$1" ] || fail "expected reason '$1', got '$WK_LAUNCH_VERIFY_REASON'"
}

wait_for_screen_name() { # $1=full screen name
  local full_name="$1" n=0
  while [ "$n" -lt 40 ]; do
    "$SCREEN" -ls 2>/dev/null | awk -v target="$full_name" '
      $1 ~ /^[0-9]+\./ { n=$1; sub(/^[0-9]+\./, "", n); if (n == target) found=1 }
      END { exit(found ? 0 : 1) }
    ' && return 0
    n=$((n + 1))
    sleep 0.05
  done
  return 1
}

test_session_root() { # $1=full screen name -> server pid
  # Dead / "Remote or dead" の行は PID が再利用されている恐れがあるので使わない。
  "$SCREEN" -ls 2>/dev/null | awk -v target="$1" '
    $1 ~ /^[0-9]+\./ && $0 !~ /[Dd]ead/ {
      logical=$1; sub(/^[0-9]+\./, "", logical)
      if (logical == target) { id=$1; sub(/\..*/, "", id); print id; exit }
    }
  '
}

test_descendant_pids() { # $1=screen server pid -> all child pids, one per line
  local root="$1" current child index=0
  local -a queue=("$root")
  while [ "$index" -lt "${#queue[@]}" ]; do
    current="${queue[$index]}"
    index=$((index + 1))
    while IFS= read -r child; do
      [ -n "$child" ] || continue
      printf '%s\n' "$child"
      queue+=("$child")
    done < <(wk_direct_child_pids "$current")
  done
}

start_sleep() { # $1=full screen name $2=cwd
  local full_name="$1" cwd="$2"
  "$SCREEN" -U -dmS "$full_name" bash -lc "cd '$cwd' && exec /bin/sleep 60"
  TEST_SESSIONS+=("$full_name")
  wait_for_screen_name "$full_name" || fail "screen did not appear: $full_name"
}

start_fake_claude() { # $1=full screen name $2=cwd $3=argv[0] to match CLA
  local full_name="$1" cwd="$2" argv0="$3"
  "$SCREEN" -U -dmS "$full_name" bash -lc "cd '$cwd' && exec -a '$argv0' /bin/sleep 60"
  TEST_SESSIONS+=("$full_name")
  wait_for_screen_name "$full_name" || fail "screen did not appear: $full_name"
}

start_fake_req_spawner() { # $1..$7 required, $8=expected args, $9=result delay
  local req_dir="$1" result_dir="$2" expected_name="$3" base_name="$4" cwd="$5" argv0="$6" marker="$7" expected_args="${8:---base-name $4}" result_delay="${9:-0.5}"
  (
    local request line request_id expected_prefix n=0
    shopt -s nullglob
    expected_prefix="${expected_name}"$'\t'"${expected_args}"
    while [ "$n" -lt 100 ]; do
      for request in "$req_dir"/*.req; do
        [ -f "$request" ] || continue
        line="$(<"$request")"
        python3 -c 'import base64, sys
name, payload = sys.argv[1].split("\t", 1)
assert name == sys.argv[2] and payload.startswith("@argv-v1 ")
args = base64.b64decode(payload.split(" ", 1)[1]).decode().split("\0")
assert all(part in args for part in sys.argv[3].split())' "$line" "$expected_name" "$expected_args" || exit 1
        request_id="$(basename "$request" .req)"
        rm -f "$request"
        "$SCREEN" -U -dmS "${PFX}${expected_name}" bash -lc "cd '$cwd' && exec -a '$argv0' /bin/sleep 60"
        sleep "$result_delay"
        touch "$marker"
        printf 'OK spawned\n' > "$result_dir/$request_id.result"
        exit 0
      done
      n=$((n + 1))
      sleep 0.05
    done
    exit 1
  ) &
  TEST_SPAWNER_PID=$!
}

token="$$-${RANDOM}x"
base="serial-${token}"
good_dir="$TEST_TMP/good"
wrong_dir="$TEST_TMP/wrong"
mkdir -p "$good_dir" "$wrong_dir"

# Unit: bash 3.2 + nounset must preserve zero/two args for optional restart config.
(
  set -u
  arr=()
  set -- "${arr[@]+"${arr[@]}"}"
  assert_eq "$#" "0"
  arr=(--config-dir foo)
  set -- "${arr[@]+"${arr[@]}"}"
  assert_eq "$#" "2"
  assert_eq "$1" "--config-dir"
  assert_eq "$2" "foo"
)
pass "restart config array expansion is nounset-safe on bash 3.2"

# Regression: keep the nounset-safe expansion on the actual restart request line.
grep -Fqx '    WK_RESTART_NAME="$name" WK_LIFECYCLE_LOCK_HELD=1 "$sc_req_command" "$name" --exact-name --resume "$sid" --agent "$restart_agent" "${restart_config_args[@]+"${restart_config_args[@]}"}" "$dir"' "$ROOT/bin/sc" \
  || fail "sc restart must use nounset-safe restart_config_args expansion"
pass "wk restart uses nounset-safe config array expansion"

# Unit: legacy PID ledger (~/.cache/rc/sids/<name>.pid). rc_dispatch_task_reminder.py
# resolves a wk session name to this file's screen-server pid for kill/down ownership
# checks, so the written pid must be the screen server's, not a claude descendant's.
legacy_pid_dir="$TEST_TMP/legacy-pid-dir"
legacy_name="legacy-pid-${token}"
legacy_full="${PFX}${legacy_name}"
start_sleep "$legacy_full" "$good_dir"
legacy_server_pid=$(test_session_root "$legacy_full")
[ -n "$legacy_server_pid" ] || fail "could not resolve screen server pid for $legacy_full"

WK_LEGACY_PID_DIR="$legacy_pid_dir" wk_write_legacy_pid "$legacy_name" "$legacy_server_pid" \
  || fail "wk_write_legacy_pid failed for a live screen server pid"
legacy_pid_file="$legacy_pid_dir/$legacy_name.pid"
[ -s "$legacy_pid_file" ] || fail "legacy pid ledger not written: $legacy_pid_file"
assert_eq "$(awk 'END{print NR}' "$legacy_pid_file")" "1"
assert_eq "$(cut -f1 "$legacy_pid_file")" "$legacy_server_pid"
[ -n "$(cut -f2 "$legacy_pid_file")" ] || fail "legacy pid ledger missing started-at generation field"
pass "wk_write_legacy_pid records the screen server pid with a started-at generation guard"

WK_LEGACY_PID_DIR="$legacy_pid_dir" wk_write_legacy_pid "$legacy_name" "not-a-pid" \
  && fail "wk_write_legacy_pid accepted a non-numeric pid"
pass "wk_write_legacy_pid rejects a non-numeric pid"

# Unit: archive idle判定は閾値ちょうどを含み、0日でも未来mtimeを除外する。
archive_now=2000000000
archive_seven_days=$((7 * 86400))
wk_archive_is_idle "$archive_now" "$archive_now" 0 || fail "zero-day threshold did not include current mtime"
wk_archive_is_idle "$((archive_now - 1))" "$archive_now" 0 || fail "zero-day threshold did not include past mtime"
if wk_archive_is_idle "$((archive_now + 1))" "$archive_now" 0; then
  fail "zero-day threshold included a future mtime"
fi
wk_archive_is_idle "$((archive_now - archive_seven_days))" "$archive_now" 7 || fail "seven-day threshold excluded its boundary"
if wk_archive_is_idle "$((archive_now - archive_seven_days + 1))" "$archive_now" 7; then
  fail "seven-day threshold included a newer mtime"
fi
pass "archive idle detection honors zero and seven day thresholds"

# Unit: archive metadataは固定ヘッダと区切りの後に本文を書き、各値を読み戻せる。
archive_file="$TEST_TMP/archive/nested/sample.md"
archive_body="目的: archive追加
次の手順: CLIを確認"
archive_last="2033-05-18T12:33:20+09:00"
archive_at="2033-05-25T12:33:20+09:00"
wk_archive_write_metadata "$archive_file" "sample" "$good_dir" "sid-123" "$archive_last" "$archive_at" "$archive_body"
assert_eq "$(<"$archive_file")" "name: sample
dir: $good_dir
sid: sid-123
last_active: $archive_last
archived_at: $archive_at
---
$archive_body"
assert_eq "$(wk_archive_read_metadata "$archive_file" name)" "sample"
assert_eq "$(wk_archive_read_metadata "$archive_file" dir)" "$good_dir"
assert_eq "$(wk_archive_read_metadata "$archive_file" sid)" "sid-123"
assert_eq "$(wk_archive_read_metadata "$archive_file" last_active)" "$archive_last"
assert_eq "$(wk_archive_read_metadata "$archive_file" archived_at)" "$archive_at"
assert_eq "$(wk_archive_read_metadata "$archive_file" summary)" "目的: archive追加"
assert_eq "$(wk_archive_summary_prompt)" "この会話でこれまで行った作業を、再開時に読む前提で日本語10行以内に要約してください。含める項目: 目的/現在の状態/未完了・次の手順/関連ファイル。ツールは使わず、要約だけを返してください。"
pass "archive metadata round-trips headers and summary first line"

# Unit: 同じ名前の別会話を保存しても、前の会話の要約は previous/ に残る。
wk_archive_write_metadata "$archive_file" "sample" "$good_dir" "sid-123" "$archive_last" "$archive_at" "updated"
[ ! -e "${archive_file%/*}/previous" ] || fail "same conversation created a previous copy"
wk_archive_write_metadata "$archive_file" "sample" "$good_dir" "sid-789" "$archive_last" "$archive_at" "newer"
assert_eq "$(wk_archive_read_metadata "$archive_file" summary)" "newer"
assert_eq "$(wk_archive_read_metadata "${archive_file%/*}/previous/sample-sid-123.md" summary)" "updated"
printf 'name: sample\nsid: ../bad\n---\nbroken header\n' > "$archive_file"
wk_archive_write_metadata "$archive_file" "sample" "$good_dir" "sid-789" "$archive_last" "$archive_at" "after broken"
assert_eq "$(wk_archive_read_metadata "$archive_file" summary)" "after broken"
assert_eq "$(wk_archive_read_metadata "${archive_file%/*}/previous/sample-unknown.md" summary)" "broken header"
pass "archive keeps the summary of an earlier conversation with the same name"

# Unit: 要約取得エラーは理由付きplaceholder本文として保存する。
archive_failed_file="$TEST_TMP/archive/failed.md"
wk_archive_write_metadata "$archive_failed_file" "failed" "$wrong_dir" "sid-456" "$archive_last" "$archive_at" "ignored" "wk cmd timeout"
assert_eq "$(wk_archive_read_metadata "$archive_failed_file" summary)" "(summary unavailable: wk cmd timeout)"
assert_eq "$(tail -n 1 "$archive_failed_file")" "(summary unavailable: wk cmd timeout)"
pass "archive metadata writes unavailable summary reason"

# Unit: archive用sid参照はcase-insensitive FSでも実ファイル名の大小文字を区別する。
sid_exact_home="$TEST_TMP/archive-sid-exact/home"
sid_exact_dir="$sid_exact_home/.local/share/wk-spawn/sid"
mkdir -p "$sid_exact_dir"
printf 'session\t%s\n' "$good_dir" > "$sid_exact_dir/Foo.sid"
if (HOME="$sid_exact_home"; wk_sid_file_exact "foo"); then
  fail "case-mismatched archive sid file unexpectedly matched"
fi
(HOME="$sid_exact_home"; wk_sid_file_exact "Foo") || fail "exactly cased archive sid file did not match"
pass "archive sid lookup requires exact filename casing"

# Unit: an unused base starts at 1.
empty_base="empty-${token}"
assert_eq "$(wk_allocate_name "$empty_base")" "${empty_base}-1"
pass "allocate -1 when no matching session exists"

# Unit: sid台帳直下に登録済みの <base>-N[_yyy].sid は採番で避ける(REFUSED回避)。
# generations/ 配下の過去世代ファイルは対象外。壊れた/読めない/danglingも予約扱い。
sid_reserved_home="$TEST_TMP/sid-reserved-home"
sid_reserved_dir="$sid_reserved_home/.local/share/wk-spawn/sid"
sid_reserved_base="sid-reserved-${token}"
mkdir -p "$sid_reserved_dir"
printf 'broken\n' > "$sid_reserved_dir/${sid_reserved_base}-1.sid"
ln -s "$sid_reserved_dir/missing-target" "$sid_reserved_dir/${sid_reserved_base}-4_suffix.sid"
printf 'unreadable\n' > "$sid_reserved_dir/${sid_reserved_base}-7.sid"
chmod 000 "$sid_reserved_dir/${sid_reserved_base}-7.sid"
sid_reserved_folded=$(printf '%s' "$sid_reserved_base" | LC_ALL=C tr '[:lower:]' '[:upper:]')
printf 'case-collision\n' > "$sid_reserved_dir/${sid_reserved_folded}-9.sid"
mkdir -p "$sid_reserved_dir/generations"
printf 'old\n' > "$sid_reserved_dir/generations/${sid_reserved_base}-12.old.sid"
assert_eq "$(HOME="$sid_reserved_home" wk_allocate_name "$sid_reserved_base")" "${sid_reserved_base}-8"
assert_eq "$(HOME="$sid_reserved_home" wk_allocate_name "$sid_reserved_base" cc)" "${sid_reserved_base}-8_cc"
pass "allocate names skip names registered in sid ledger (not generations/)"

# Unit: 大小文字だけ違う台帳名(sc new が case-colliding で拒否する)は選ばない。
sid_fold_home="$TEST_TMP/sid-fold-home"
sid_fold_dir="$sid_fold_home/.local/share/wk-spawn/sid"
mkdir -p "$sid_fold_dir"
: > "$sid_fold_dir/SID-FOLD-${token}-1.sid"
: > "$sid_fold_dir/SID-FOLD-${token}-2_QA.sid"
assert_eq "$(HOME="$sid_fold_home" wk_allocate_name "sid-fold-${token}")" "sid-fold-${token}-2"
assert_eq "$(HOME="$sid_fold_home" wk_allocate_name "sid-fold-${token}" cc)" "sid-fold-${token}-1_cc"
: > "$sid_fold_dir/SID-FOLD-${token}-1_QA.sid"
assert_eq "$(HOME="$sid_fold_home" wk_allocate_name "sid-fold-${token}" qa)" "sid-fold-${token}-3_qa"
pass "allocate names skip ledger names that differ only in case"

# [e] The allocation gate distinguishes an alive wk/rc screen, an orphaned
# matching Claude (unknown), and a conclusively absent name.
lifecycle_name="lifecycle-${token}-1"
start_sleep "${LEGACY_PFX}${lifecycle_name}" "$good_dir"
assert_eq "$(wk_session_lifecycle_state "$lifecycle_name" /not/a/claude)" "alive"
"$SCREEN" -S "${LEGACY_PFX}${lifecycle_name}" -X quit >/dev/null 2>&1 || true
sleep 0.1
assert_eq "$(
  wk_resolve_session() { return 1; }
  wk_find_named_claude_pid() { printf '12345\n'; }
  wk_session_lifecycle_state "$lifecycle_name" /fake/claude
)" "unknown"
assert_eq "$(
  wk_resolve_session() { return 1; }
  wk_find_named_claude_pid() { return 1; }
  wk_session_lifecycle_state "$lifecycle_name" /fake/claude
)" "absent"
pass "[e] lifecycle state is alive/unknown/absent and includes rc- screens"

# Unit: only exact base-N entries contribute; wk-/rc- entries share the same ls source.
start_sleep "${PFX}${base}-1" "$good_dir"
start_sleep "${PFX}${base}-7" "$good_dir"
start_sleep "${LEGACY_PFX}${base}-4" "$good_dir"
assert_eq "$(wk_allocate_name "$base")" "${base}-8"
pass "allocate next name from managed screen sessions"

# Unit: <base>-N_yyy(--suffix由来)entries share the same counter as plain <base>-N,
# so a later --suffix allocation never collides with a bare one for the same base
# (and vice versa). wk_allocate_name's suffix arg only changes the *output* format.
start_sleep "${PFX}${base}-99_suffix" "$good_dir"
assert_eq "$(wk_allocate_name "$base")" "${base}-100"
assert_eq "$(wk_allocate_name "$base" "cc")" "${base}-100_cc"
pass "suffixed sessions count toward the shared base counter"

# Unit: explicitly numbered/legacy suffix names must remain unchanged.
assert_eq "$(wk_allocate_name "${base}-3")" "${base}-3"
assert_eq "$(wk_allocate_name "${base}2")" "${base}2"
assert_eq "$(wk_allocate_name "${base}-5_cc")" "${base}-5_cc"
pass "preserve an explicitly numbered name"

# Unit: an already-finalized <base>-N_yyy name must be preserved even when yyy
# itself contains a dash (e.g. --suffix pr-review). bin/wk's --base-name check
# (^[0-9]+(_.+)?$) already allows a dash in yyy, so this "already finalized"
# detection must match it or re-invoking wk_allocate_name on the full name would
# double-suffix it (<base>-5_pr-review-1).
assert_eq "$(wk_allocate_name "${base}-5_pr-review")" "${base}-5_pr-review"
pass "preserve an explicitly numbered name with a dash inside its yyy suffix"

# Unit: an explicit --suffix must always win over the unanchored "already
# finalized" detection, even when the requested base name itself happens to
# look like an already-numbered/suffixed name (e.g. a plain base name that
# coincidentally ends in a digit, or matches "-N_word"). Silently dropping
# --suffix here would surprise the caller (2026-09 Codexレビューで検出した
# 第2ラウンドの回帰).
coincidental_digit="coincidental-${token}2"
assert_eq "$(wk_allocate_name "$coincidental_digit" "qa")" "${coincidental_digit}-1_qa"
coincidental_suffixed="coincidental-${token}-1_alpha"
assert_eq "$(wk_allocate_name "$coincidental_suffixed" "qa")" "${coincidental_suffixed}-1_qa"
pass "an explicit --suffix always allocates, even over a coincidentally-finalized-looking base"

# Unit: automatic base-N still uses the unchanged resolve_dir stripping behavior.
GH="$TEST_TMP"
WK_PROJECTS_CONF="$TEST_TMP/no-projects.conf"
mkdir -p "$GH/$base"
assert_eq "$(resolve_dir "${base}-42" "")" "$GH/$base"
pass "resolve an allocated name to its existing base directory"

# Unit: a --suffix由来の <base>-N_yyy name resolves via the same base directory,
# not by matching "<base>_yyy" as a whole (wk-req --suffix's dir resolution).
assert_eq "$(resolve_dir "${base}-42_cc" "")" "$GH/$base"
pass "resolve a suffixed allocated name to its existing base directory"

# Unit: same base-directory resolution must hold when yyy itself contains a dash.
assert_eq "$(resolve_dir "${base}-42_pr-review" "")" "$GH/$base"
pass "resolve a dash-containing suffixed name to its existing base directory"

# Unit: resolve_dir must prefer the shortest working "-N_" split when yyy itself
# contains a substring shaped like another "-N_" delimiter (e.g. --suffix
# review-2_qa). A single greedy ^(.+-[0-9]+)_.+$ regex would mis-parse this as
# base="${base}-42_review-2" instead of "${base}" (2026-09 Codexレビューで検出).
assert_eq "$(resolve_dir "${base}-42_review-2_qa" "")" "$GH/$base"
pass "resolve a suffix containing an embedded -N_ lookalike to the correct base"

# Unit: conversely, when the *base itself* already looks like "<x>-N_<y>"
# (registered as its own alias/directory), resolve_dir must prefer the longer,
# more specific candidate over a shorter accidental split. A single leftmost-only
# heuristic would wrongly strip down to "${base}" here instead of
# "${base}-1_alpha" (2026-09 Codexレビューで検出した第2ラウンドの回帰).
mkdir -p "$GH/${base}-1_alpha"
assert_eq "$(resolve_dir "${base}-1_alpha-1_qa" "")" "$GH/${base}-1_alpha"
pass "resolve a base that itself contains a -N_ lookalike to the longer, real base"

# Unit: directory and sid fallbacks must keep case-sensitive names on macOS.
case_root="$TEST_TMP/case-sensitive-resolve"
case_gh="$case_root/gh"
case_home="$case_root/home"
case_conf="$case_root/no-projects.conf"
case_lower="project-a-${token}"
case_mismatch="PROJECT-A-${token}"
mkdir -p "$case_gh/$case_lower" "$case_home"
GH="$case_gh"
WK_PROJECTS_CONF="$case_conf"

case_dir_bad_stdout="$case_root/dir-mismatch.stdout"
case_dir_bad_stderr="$case_root/dir-mismatch.stderr"
if (HOME="$case_home"; resolve_dir "$case_mismatch" "") >"$case_dir_bad_stdout" 2>"$case_dir_bad_stderr"; then
  fail "case-mismatched directory unexpectedly resolved"
fi
[ ! -s "$case_dir_bad_stdout" ] || fail "case-mismatched directory failure wrote stdout: $(<"$case_dir_bad_stdout")"
assert_eq "$(<"$case_dir_bad_stderr")" "wk: unknown session name: $case_mismatch (pass an explicit directory, or add it to $case_conf)"
pass "reject a case-mismatched project directory"

case_dir_exact="$(
  HOME="$case_home"
  resolve_dir "$case_lower" ""
)"
assert_eq "$case_dir_exact" "$case_gh/$case_lower"
pass "resolve an exactly cased project directory"

sid_lower="sid-project-a-${token}"
sid_mismatch="SID-PROJECT-A-${token}"
sid_dir="$case_home/.local/share/wk-spawn/sid"
sid_target="$case_root/sid-target"
mkdir -p "$sid_dir" "$sid_target"
printf 'session\t%s\n' "$sid_target" > "$sid_dir/$sid_lower.sid"

case_sid_bad_stdout="$case_root/sid-mismatch.stdout"
case_sid_bad_stderr="$case_root/sid-mismatch.stderr"
if (HOME="$case_home"; resolve_dir "$sid_mismatch" "") >"$case_sid_bad_stdout" 2>"$case_sid_bad_stderr"; then
  fail "case-mismatched sid file unexpectedly resolved"
fi
[ ! -s "$case_sid_bad_stdout" ] || fail "case-mismatched sid failure wrote stdout: $(<"$case_sid_bad_stdout")"
assert_eq "$(<"$case_sid_bad_stderr")" "wk: unknown session name: $sid_mismatch (pass an explicit directory, or add it to $case_conf)"
pass "reject a case-mismatched sid file"

case_sid_exact="$(
  HOME="$case_home"
  resolve_dir "$sid_lower" ""
)"
assert_eq "$case_sid_exact" "$(cd "$sid_target" && pwd)"
pass "resolve an exactly cased sid file"

# Integration: the entry points reject the mismatch but retain the casefolded hint.
case_wk_stdout="$case_root/wk-mismatch.stdout"
case_wk_stderr="$case_root/wk-mismatch.stderr"
if HOME="$case_home" \
  WK_SCREEN="$SCREEN" \
  WK_PROJECTS_CONF="$case_conf" \
  WK_PROJECTS_BASE="$case_gh" \
  WK_LAUNCH_TIMEOUT_SEC=0 \
  "$ROOT/bin/wk" new "$case_mismatch" --exact-name >"$case_wk_stdout" 2>"$case_wk_stderr"; then
  fail "wk new unexpectedly resolved a case-mismatched directory"
fi
[ ! -s "$case_wk_stdout" ] || fail "wk new case-mismatch failure wrote stdout: $(<"$case_wk_stdout")"
assert_eq "$(<"$case_wk_stderr")" "FAIL $case_mismatch - dir解決失敗 (候補: $case_lower)"
pass "wk new reports a hint for a case-mismatched directory"

case_req_stdout="$case_root/wk-req-mismatch.stdout"
case_req_stderr="$case_root/wk-req-mismatch.stderr"
if HOME="$case_home" \
  WK_SCREEN="$SCREEN" \
  WK_PROJECTS_CONF="$case_conf" \
  WK_PROJECTS_BASE="$case_gh" \
  WK_REQUEST_TIMEOUT_SEC=0 \
  WK_LAUNCH_TIMEOUT_SEC=0 \
  "$ROOT/bin/wk-req" "$case_mismatch" --exact-name >"$case_req_stdout" 2>"$case_req_stderr"; then
  fail "wk-req unexpectedly resolved a case-mismatched directory"
fi
[ ! -s "$case_req_stdout" ] || fail "wk-req case-mismatch failure wrote stdout: $(<"$case_req_stdout")"
assert_eq "$(<"$case_req_stderr")" "FAIL $case_mismatch - dir解決失敗 (候補: $case_lower)"
pass "wk-req reports a hint for a case-mismatched directory"

# Unit: dir resolution hints normalize input, score candidates, and aggregate aliases by directory.
hint_root="$TEST_TMP/dir-candidates"
hint_conf="$hint_root/projects.conf"
hint_gh="$hint_root/gh"
hint_home="$hint_root/home"
hint_workspace="$hint_home/workspace"
hint_shift_dir="$hint_root/config/project-a"
hint_orangewood_dir="$hint_root/config/orangewood-scout"
hint_project_m_dir="$hint_root/config/module"
hint_launcher_dir="$hint_root/launcher"
hint_shared_a="$hint_root/first/shared"
hint_shared_b="$hint_root/second/shared"
mkdir -p \
  "$hint_shift_dir" "$hint_orangewood_dir" "$hint_project_m_dir" "$hint_launcher_dir" \
  "$hint_shared_a" "$hint_shared_b" "$hint_workspace/home-direct-only" \
  "$hint_gh/gh-direct-only" "$hint_gh/abxy-guard" \
  "$hint_gh/limit-a" "$hint_gh/limit-b" "$hint_gh/limit-c" \
  "$hint_gh/limit-d" "$hint_gh/limit-e" "$hint_gh/limit-f"
printf '%s\n' \
  '# comment' \
  '' \
  "  demo , project-b , project-a  |$hint_shift_dir|claude" \
  "oc|$hint_orangewood_dir|claude" \
  "module,m2|$hint_project_m_dir|claude" \
  "launcher-alias|$hint_launcher_dir|claude" \
  "workspace-root|$hint_workspace|claude" \
  "shared-a|$hint_shared_a|claude" \
  "shared-b|$hint_shared_b|claude" > "$hint_conf"
WK_PROJECTS_CONF="$hint_conf"
GH="$hint_gh"
hint_candidates() { HOME="$hint_home" dir_candidates_hint "$1"; }

assert_eq "$(hint_candidates "projecta")" "project-a [demo, project-b]"
pass "hint aggregates all aliases for a normalized exact match"

assert_eq "$(hint_candidates "PROJECT-A")" "project-a [demo, project-b]"
pass "hint ignores case and separators when matching aliases"

for suffix in _v7 _7 -7; do
  assert_eq "$(hint_candidates "project-a${suffix}")" "project-a [demo, project-b]"
done
pass "hint strips numbered and variant suffixes while normalizing"

assert_eq "$(hint_candidates "Orangewood")" "orangewood-scout [oc]"
pass "hint finds an Orangewood directory by normalized prefix"

assert_eq "$(hint_candidates "scout")" "orangewood-scout [oc]"
pass "hint finds a directory from a hyphen-delimited token"

assert_eq "$(hint_candidates "oragnewood")" "orangewood-scout [oc]"
pass "hint finds a Levenshtein spelling variant in a directory token"

assert_eq "$(hint_candidates "abc")" ""
pass "hint excludes three-character queries from Levenshtein matching"

assert_eq "$(hint_candidates "module")" "module [m2]"
pass "hint displays sibling aliases for the same directory"

assert_eq "$(hint_candidates "launcher-alias")" "launcher [launcher-alias]"
pass "hint includes projects.conf directories outside GH"

assert_eq "$(hint_candidates "workspace-root")" "workspace [workspace-root]"
pass "hint includes projects.conf entries for the workspace root"

assert_eq "$(hint_candidates "gh-direct-only")" "gh-direct-only"
pass "hint includes direct children of GH"

assert_eq "$(hint_candidates "home-direct-only")" "home-direct-only"
pass "hint includes direct children of HOME workspace"

assert_eq "$(hint_candidates "shared")" "shared ($hint_shared_a) [shared-a], shared ($hint_shared_b) [shared-b]"
pass "hint distinguishes different directories with the same basename"

assert_eq "$(hint_candidates "limit")" "limit-a, limit-b, limit-c, limit-d, limit-e"
pass "hint returns five score-sorted candidates with stable ties"

no_hint_name="zz"
assert_eq "$(hint_candidates "$no_hint_name")" ""
pass "hint returns empty output for unrelated short input"

# Integration: both new entry points add hints only when directory resolution fails.
hint_expected="orangewood-scout [oc]"
new_fail_stdout="$TEST_TMP/wk-new-fail.stdout"
new_fail_stderr="$TEST_TMP/wk-new-fail.stderr"
if HOME="$hint_home" \
  WK_SCREEN="$SCREEN" \
  WK_PROJECTS_CONF="$hint_conf" \
  WK_PROJECTS_BASE="$hint_gh" \
  "$ROOT/bin/wk" new Orangewood --exact-name >"$new_fail_stdout" 2>"$new_fail_stderr"; then
  fail "wk new unexpectedly resolved a missing directory"
fi
[ ! -s "$new_fail_stdout" ] || fail "wk new failure wrote stdout: $(<"$new_fail_stdout")"
assert_eq "$(<"$new_fail_stderr")" "FAIL Orangewood - dir解決失敗 (候補: $hint_expected)"
pass "wk new reports matching directory candidates on failure"

req_fail_stdout="$TEST_TMP/wk-req-fail.stdout"
req_fail_stderr="$TEST_TMP/wk-req-fail.stderr"
if HOME="$hint_home" \
  WK_SCREEN="$SCREEN" \
  WK_PROJECTS_CONF="$hint_conf" \
  WK_PROJECTS_BASE="$hint_gh" \
  "$ROOT/bin/wk-req" Orangewood --exact-name >"$req_fail_stdout" 2>"$req_fail_stderr"; then
  fail "wk-req unexpectedly resolved a missing directory"
fi
[ ! -s "$req_fail_stdout" ] || fail "wk-req failure wrote stdout: $(<"$req_fail_stdout")"
assert_eq "$(<"$req_fail_stderr")" "FAIL Orangewood - dir解決失敗 (候補: $hint_expected)"
pass "wk-req reports matching directory candidates on failure"

new_no_hint_stdout="$TEST_TMP/wk-new-no-hint.stdout"
new_no_hint_stderr="$TEST_TMP/wk-new-no-hint.stderr"
if HOME="$hint_home" \
  WK_SCREEN="$SCREEN" \
  WK_PROJECTS_CONF="$hint_conf" \
  WK_PROJECTS_BASE="$hint_gh" \
  "$ROOT/bin/wk" new "$no_hint_name" --exact-name >"$new_no_hint_stdout" 2>"$new_no_hint_stderr"; then
  fail "wk new unexpectedly resolved a no-hint directory"
fi
[ ! -s "$new_no_hint_stdout" ] || fail "wk new no-hint failure wrote stdout: $(<"$new_no_hint_stdout")"
assert_eq "$(<"$new_no_hint_stderr")" "FAIL ${no_hint_name} - dir解決失敗"
pass "wk new preserves the no-candidate failure message"

# Unit/integration: scan proposes conf rows for unregistered direct children of GH.
scan_root="$TEST_TMP/scan"
scan_home="$scan_root/home"
scan_gh="$scan_home/gh"
scan_conf="$scan_root/projects.conf"
scan_link_target="$scan_root/link-target"
mkdir -p \
  "$scan_gh/registered" "$scan_gh/orangewood-scout" "$scan_gh/module" "$scan_gh/wk" \
  "$scan_gh/.hidden" "$scan_link_target"
ln -s "$scan_gh/registered" "$scan_home/registered-link"
ln -s "$scan_link_target" "$scan_gh/linked-project"
printf 'ordinary file\n' > "$scan_gh/not-a-directory"
printf '%s\n' \
  '# scan fixture' \
  '' \
  ' registered-alias |$HOME/registered-link/|claude' > "$scan_conf"

scan_candidates() {
  HOME="$scan_home" WK_PROJECTS_CONF="$scan_conf" GH="$scan_gh" wk_scan_candidates
}
scan_expected="$(printf '%s\n' \
  "linked-project,linkedproject,lp|$scan_gh/linked-project" \
  "module,mod|$scan_gh/module" \
  "orangewood-scout,orangewoodscout,os|$scan_gh/orangewood-scout" \
  "wk|$scan_gh/wk")"
scan_output="$(scan_candidates)"

assert_eq "$(printf '%s\n' "$scan_output" | sed -n '/^orangewood-scout,/p')" \
  "orangewood-scout,orangewoodscout,os|$scan_gh/orangewood-scout"
case "$scan_output" in *"$scan_gh/registered"*) fail "scan included a registered directory";; esac
scan_conf_before="$(<"$scan_conf")"
scan_cli_output="$(HOME="$scan_home" WK_SCREEN="$SCREEN" WK_PROJECTS_CONF="$scan_conf" \
  WK_PROJECTS_BASE="$scan_gh" "$ROOT/bin/wk" scan)"
assert_eq "$scan_cli_output" "$scan_expected
4 candidate(s). Run 'sc scan --apply' to append to $scan_conf"
assert_eq "$(<"$scan_conf")" "$scan_conf_before"
pass "scan excludes registered directories and proposes project aliases"

assert_eq "$(printf '%s\n' "$scan_output" | sed -n '/^module,/p')" "module,mod|$scan_gh/module"
assert_eq "$(printf '%s\n' "$scan_output" | sed -n '/^wk|/p')" "wk|$scan_gh/wk"
pass "scan proposes single-token abbreviations only for long names"

assert_eq "$scan_output" "$scan_expected"
pass "scan includes directory symlinks but excludes hidden directories and regular files"

scan_collision_conf="$scan_root/collision-projects.conf"
printf '%s\n' \
  'registered-alias|$HOME/registered-link/|claude' \
  "existing, OS |$scan_root/existing|claude" > "$scan_collision_conf"
scan_collision_output="$(HOME="$scan_home" WK_PROJECTS_CONF="$scan_collision_conf" \
  GH="$scan_gh" wk_scan_candidates)"
assert_eq "$(printf '%s\n' "$scan_collision_output" | sed -n '/^orangewood-scout,/p')" \
  "orangewood-scout,orangewoodscout|$scan_gh/orangewood-scout"

scan_pair_gh="$scan_root/candidate-collisions"
mkdir -p \
  "$scan_pair_gh/alpha-project" "$scan_pair_gh/another-place" \
  "$scan_pair_gh/orangewood-scout" "$scan_pair_gh/os"
scan_pair_output="$(HOME="$scan_home" WK_PROJECTS_CONF="$scan_root/no-collision-conf" \
  GH="$scan_pair_gh" wk_scan_candidates)"
assert_eq "$scan_pair_output" "alpha-project,alphaproject|$scan_pair_gh/alpha-project
another-place,anotherplace|$scan_pair_gh/another-place
orangewood-scout,orangewoodscout|$scan_pair_gh/orangewood-scout
os|$scan_pair_gh/os"
pass "scan omits abbreviations that collide with configured or scanned aliases"

scan_apply_conf="$scan_root/apply/projects.conf"
mkdir -p "${scan_apply_conf%/*}"
printf '%s' ' registered-alias |$HOME/registered-link/|claude' > "$scan_apply_conf"
scan_apply_output="$(HOME="$scan_home" WK_PROJECTS_CONF="$scan_apply_conf" \
  GH="$scan_gh" wk_scan_apply)"
assert_eq "$scan_apply_output" "$scan_expected"
assert_eq "$(<"$scan_apply_conf")" " registered-alias |\$HOME/registered-link/|claude
$scan_expected"
assert_eq "$(wc -l < "$scan_apply_conf" | tr -d ' ')" "5"
assert_eq "$(HOME="$scan_home" WK_PROJECTS_CONF="$scan_apply_conf" \
  GH="$scan_gh" wk_scan_candidates)" ""

scan_newline_conf="$scan_root/apply-newline/projects.conf"
mkdir -p "${scan_newline_conf%/*}"
printf '%s\n' ' registered-alias |$HOME/registered-link/|claude' > "$scan_newline_conf"
scan_newline_output="$(HOME="$scan_home" WK_PROJECTS_CONF="$scan_newline_conf" \
  GH="$scan_gh" wk_scan_apply)"
assert_eq "$scan_newline_output" "$scan_expected"
assert_eq "$(<"$scan_newline_conf")" " registered-alias |\$HOME/registered-link/|claude
$scan_expected"
assert_eq "$(wc -l < "$scan_newline_conf" | tr -d ' ')" "5"

scan_new_conf="$scan_root/new-config/nested/projects.conf"
scan_all_expected="$(printf '%s\n' \
  "linked-project,linkedproject,lp|$scan_gh/linked-project" \
  "module,mod|$scan_gh/module" \
  "orangewood-scout,orangewoodscout,os|$scan_gh/orangewood-scout" \
  "registered,reg|$scan_gh/registered" \
  "wk|$scan_gh/wk")"
scan_apply_cli_output="$(HOME="$scan_home" WK_SCREEN="$SCREEN" WK_PROJECTS_CONF="$scan_new_conf" \
  WK_PROJECTS_BASE="$scan_gh" "$ROOT/bin/wk" scan --apply)"
assert_eq "$scan_apply_cli_output" "$scan_all_expected
appended 5 line(s) to $scan_new_conf"
[ -f "$scan_new_conf" ] || fail "scan --apply did not create a missing projects.conf"
assert_eq "$(HOME="$scan_home" WK_SCREEN="$SCREEN" WK_PROJECTS_CONF="$scan_new_conf" \
  WK_PROJECTS_BASE="$scan_gh" "$ROOT/bin/wk" scan)" "no new directories under $scan_gh"
pass "scan apply appends candidates, creates config parents, and is idempotent"

# Integration: an exact wk window plus its child Claude argv/cwd satisfies launch.
verify_name="verify-${token}"
fake_argv0="$TEST_TMP/claude"
CLA="$fake_argv0"
start_fake_claude "${PFX}${verify_name}" "$good_dir" "$fake_argv0"
wk_wait_for_launch "$verify_name" "$good_dir" 4 0.05 || fail "expected successful launch verification: $WK_LAUNCH_VERIFY_REASON"
[[ "$WK_LAUNCH_PID" =~ ^[0-9]+$ ]] || fail "expected numeric pid, got '$WK_LAUNCH_PID'"
pass "verify screen window and matching Claude cwd"

# Integration: each deterministic failure reason remains distinguishable.
if wk_wait_for_launch "missing-${token}" "$good_dir" 1 0.05; then
  fail "missing screen unexpectedly verified"
fi
assert_reason "タイムアウト: screen窓なし"
pass "report a missing screen window"

no_claude_name="no-claude-${token}"
start_sleep "${PFX}${no_claude_name}" "$good_dir"
if wk_wait_for_launch "$no_claude_name" "$good_dir" 1 0.05; then
  fail "non-Claude process unexpectedly verified"
fi
assert_reason "タイムアウト: claudeプロセスなし"
pass "report a missing Claude process"

wrong_cwd_name="wrong-cwd-${token}"
start_fake_claude "${PFX}${wrong_cwd_name}" "$wrong_dir" "$fake_argv0"
if wk_wait_for_launch "$wrong_cwd_name" "$good_dir" 1 0.05; then
  fail "wrong cwd unexpectedly verified"
fi
assert_reason "タイムアウト: cwd不一致"
pass "report a Claude cwd mismatch"

# Security regression: the Python hook owns state-path validation, so an
# untrusted configured base must stop direct wk new before a hook state file
# can be written there.
foreign_state_dir="$TEST_TMP/foreign-status"
attacker_state_dir="$TEST_TMP/attacker-status"
owner_check_base="unsafe-state-${token}"
owner_check_stdout="$TEST_TMP/state-owner.stdout"
owner_check_stderr="$TEST_TMP/state-owner.stderr"
mkdir -p "$attacker_state_dir"
ln -s "$attacker_state_dir" "$foreign_state_dir"
owner_check_home="$TEST_TMP/owner-check-home"
mkdir -p "$owner_check_home"
if HOME="$owner_check_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_STATE_DIR="$foreign_state_dir" \
  "$ROOT/bin/wk" new "$owner_check_base" "$good_dir" >"$owner_check_stdout" 2>"$owner_check_stderr"; then
  fail "wk new accepted a symlinked state base"
fi
grep -Fq 'state dir安全確認失敗' "$owner_check_stderr" \
  || fail "wk new did not report an unsafe state directory"
pass "wk new rejects a symlinked state base through hook validation"

# Integration: wk new itself shares allocation/verification and emits one stdout line.
direct_base="direct-${token}"
direct_name="${direct_base}-1"
direct_sid="direct-known-${token}"
direct_state_dir="$TEST_TMP/direct-status"
TEST_SESSIONS+=("${PFX}${direct_name}")
direct_stdout="$TEST_TMP/wk-new.stdout"
direct_stderr="$TEST_TMP/wk-new.stderr"
# HOME and SCREENDIR are isolated: otherwise wk new writes launch diagnostics under the
# real ~/.local/share/wk-spawn/launch/ and shares the real screen socket dir, which
# makes the screen-window wait flaky under run-all.sh load.
direct_home="$TEST_TMP/direct-home"
mkdir -p "$direct_home"
if ! ( umask 000; HOME="$direct_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" \
  WK_STATE_DIR="$direct_state_dir" \
  WK_LAUNCH_TIMEOUT_SEC=10 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$direct_base" --resume "$direct_sid" "$good_dir" >"$direct_stdout" 2>"$direct_stderr" ); then
  fail "wk new failed: $(<"$direct_stderr")"
fi
direct_output="$(<"$direct_stdout")"
direct_dir="$(cd "$good_dir" && pwd)"
expected_prefix="OK ${direct_name} ${direct_dir} pid="
[[ "$direct_output" == "$expected_prefix"* ]] || fail "unexpected wk new stdout: expected=$(printf '%q' "$expected_prefix") actual=$(printf '%q' "$direct_output")"
direct_pid="${direct_output##*pid=}"
[[ "$direct_pid" =~ ^[0-9]+$ ]] || fail "expected numeric wk new pid, got '$direct_pid'"
[ "$(wc -l < "$direct_stdout" | tr -d ' ')" = 1 ] || fail "wk new wrote more than one stdout line"
[ ! -s "$direct_stderr" ] || fail "unexpected wk new stderr: $(<"$direct_stderr")"
direct_state_mode="$(stat -f '%Lp' "$direct_state_dir" 2>/dev/null || true)"
if ! [[ "$direct_state_mode" =~ ^[0-7]{3,4}$ ]]; then
  direct_state_mode="$(stat -c '%a' "$direct_state_dir")"
fi
assert_eq "$direct_state_mode" "700"
pass "wk new allocates a private state directory and reports one deterministic success line"

# wk-spawn returns after the screen appears, but its launchd job must keep
# running long enough to record wk new's eventual SID-registration result.
spawn_async_home="$TEST_TMP/spawn-async-home"
spawn_async_bin="$TEST_TMP/spawn-async-bin"
spawn_async_name="spawn-async-${token}-1"
mkdir -p "$spawn_async_home/.local/bin" "$spawn_async_bin"
cat > "$spawn_async_home/.local/bin/wk" <<'SH'
#!/bin/bash
cat "$WK_SPAWN_CONTEXT_FILE" > "$HOME/spawn-context" 2>/dev/null || true
printf '123.wk-%s\t(Detached)\n' "$2" > "$HOME/screen-up"
sleep 1
printf 'late sid detection failure\n' >&2
exit 7
SH
cat > "$spawn_async_bin/screen" <<'SH'
#!/bin/bash
if [ "${1:-}" = "-ls" ] && [ -f "$HOME/screen-up" ]; then
  cat "$HOME/screen-up"
  exit 0
fi
exit 1
SH
cat > "$spawn_async_bin/launchctl" <<'SH'
#!/bin/bash
printf '%s\n' "$1" >> "$HOME/launchctl-calls"
if [ "$1" = "bootstrap" ]; then
  plist="$3"
  launch_command=$(awk '/<string>.*new / { sub(/^.*<string>/, ""); sub(/<\/string>.*$/, ""); print; exit }' "$plist")
  log_path=$(awk '/<key>StandardOutPath/ { getline; sub(/^.*<string>/, ""); sub(/<\/string>.*$/, ""); print; exit }' "$plist")
  : > "$log_path"
  /bin/bash -lc "$launch_command" > "$log_path" 2>&1 &
fi
exit 0
SH
chmod +x "$spawn_async_home/.local/bin/wk" "$spawn_async_bin/screen" "$spawn_async_bin/launchctl"
spawn_async_stdout="$TEST_TMP/spawn-async.stdout"
HOME="$spawn_async_home" PATH="$spawn_async_bin:$PATH" WK_SCREEN="$spawn_async_bin/screen" WK_SESSION_NAME=caller WK_AGENT=claude WK_DEPTH=2 WK_ROOT=origin \
  "$ROOT/bin/wk-spawn" "$spawn_async_name" > "$spawn_async_stdout" \
  || fail "wk-spawn did not return after screen startup: $(<"$spawn_async_stdout")"
grep -Fq 'screen started:' "$spawn_async_stdout" || fail "wk-spawn still describes screen startup as completed SID registration"
grep -Fq 'sid registration pending' "$spawn_async_stdout" || fail "wk-spawn omitted pending SID registration status"
grep -Fq '"parent": "caller"' "$spawn_async_home/spawn-context" || fail "wk-spawn lost caller context"
sleep 1.2
grep -Fq "source=sc-spawn name=$spawn_async_name status=SID-REGISTRATION-FAILED exit=7" \
  "$spawn_async_home/.local/share/wk-spawn/spawner.log" \
  || fail "wk-spawn did not persist the eventual wk new failure"
assert_eq "$(grep -c '^bootout$' "$spawn_async_home/launchctl-calls")" "2"
pass "wk-spawn logs the eventual SID result and boots out its completed one-shot job"

# Integration: wk-spawner.sh forwards a pre-allocated "<base>-N_yyy" name plus
# "--base-name <base>" verbatim to `wk new` (see bin/wk-spawner.sh). wk new's own
# --base-name validation must accept the "N_yyy" suffix form, not just plain "N".
suffix_base="suffix-${token}"
suffix_name="${suffix_base}-1_cc"
suffix_sid="suffix-known-${token}"
TEST_SESSIONS+=("${PFX}${suffix_name}")
suffix_stdout="$TEST_TMP/wk-new-suffix.stdout"
suffix_stderr="$TEST_TMP/wk-new-suffix.stderr"
suffix_home="$TEST_TMP/suffix-home"
mkdir -p "$suffix_home"
if ! HOME="$suffix_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" \
  WK_LAUNCH_TIMEOUT_SEC=10 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$suffix_name" --base-name "$suffix_base" --resume "$suffix_sid" "$good_dir" >"$suffix_stdout" 2>"$suffix_stderr"; then
  fail "wk new --base-name with a suffixed name failed: $(<"$suffix_stderr")"
fi
suffix_output="$(<"$suffix_stdout")"
suffix_expected_prefix="OK ${suffix_name} ${direct_dir} pid="
[[ "$suffix_output" == "$suffix_expected_prefix"* ]] || fail "unexpected wk new --base-name stdout: $(printf '%q' "$suffix_output")"
pass "wk new accepts a --suffix-allocated base-name (<base>-N_yyy)"

# Integration: wk-req waits for the spawner's final result, then applies the same
# screen/PID/cwd proof before emitting its single OK line.
req_base="req-${token}"
req_name="${req_base}-1"
req_spawn_base="$TEST_TMP/wk-spawn"
req_dir="$req_spawn_base/requests"
req_result_dir="$req_spawn_base/results"
req_marker="$TEST_TMP/req-final-result"
req_argv0="$TEST_TMP/req-claude"
mkdir -p "$req_dir" "$req_result_dir"
TEST_SESSIONS+=("${PFX}${req_name}")
start_fake_req_spawner "$req_dir" "$req_result_dir" "$req_name" "$req_base" "$good_dir" "$req_argv0" "$req_marker"
req_stdout="$TEST_TMP/wk-req.stdout"
req_stderr="$TEST_TMP/wk-req.stderr"
if ! WK_SPAWN_BASE="$req_spawn_base" \
  WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$req_argv0" \
  WK_REQUEST_TIMEOUT_SEC=5 \
  WK_REQUEST_POLL_INTERVAL_SEC=0.05 \
  WK_LAUNCH_TIMEOUT_SEC=4 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$req_base" "$good_dir" >"$req_stdout" 2>"$req_stderr"; then
  fail "wk-req failed: $(<"$req_stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake spawner failed"
TEST_SPAWNER_PID=""
[ -f "$req_marker" ] || fail "wk-req returned before the final spawner result"
req_output="$(<"$req_stdout")"
req_dir_canonical="$(cd "$good_dir" && pwd)"
req_prefix="OK ${req_name} ${req_dir_canonical} pid="
[[ "$req_output" == "$req_prefix"* ]] || fail "unexpected wk-req stdout: $(printf '%q' "$req_output")"
req_pid="${req_output##*pid=}"
[[ "$req_pid" =~ ^[0-9]+$ ]] || fail "expected numeric wk-req pid, got '$req_pid'"
[ "$(wc -l < "$req_stdout" | tr -d ' ')" = 1 ] || fail "wk-req wrote more than one stdout line"
[ ! -s "$req_stderr" ] || fail "unexpected wk-req stderr: $(<"$req_stderr")"
pass "wk-req waits for final result and returns deterministic proof"

# [h] wk-req retains the base lock from allocation through the spawner's
# completed launch result, so a second request cannot select the same base-N.
allocation_sid_dir="$TEST_TMP/allocation-sid"
allocation_base="allocation-${token}"
allocation_name="${allocation_base}-1"
allocation_ready="$TEST_TMP/allocation-ready"
allocation_release="$TEST_TMP/allocation-release"
mkdir -p "$allocation_sid_dir"
TEST_SESSIONS+=("${PFX}${allocation_name}")
(
  wk_sid_base_lock_acquire "$allocation_sid_dir" "$allocation_base" || exit 1
  held_base_lock="$WK_SID_BASE_LOCK_PATH"
  [ "$(wk_allocate_name "$allocation_base")" = "$allocation_name" ] || exit 1
  "$SCREEN" -U -dmS "${PFX}${allocation_name}" bash -lc "cd '$good_dir' && exec /bin/sleep 60" || exit 1
  wait_for_screen_name "${PFX}${allocation_name}" || exit 1
  : > "$allocation_ready"
  while [ ! -f "$allocation_release" ]; do sleep 0.02; done
  wk_sid_lock_release "$held_base_lock"
) &
allocation_holder=$!
allocation_digest=$(printf '%s' "$allocation_base" | /usr/bin/shasum -a 256 | awk '{print $1}')
allocation_lock="$allocation_sid_dir/.locks/__base_${allocation_digest}.lock"
for _ in $(seq 1 100); do [ -f "$allocation_ready" ] && break; sleep 0.02; done
[ -f "$allocation_ready" ] || fail "base allocation holder did not start its selected screen"
[ -d "$allocation_lock" ] || fail "base allocation lock did not appear"
if WK_SID_LOCK_TIMEOUT_SEC=0 wk_sid_base_lock_acquire "$allocation_sid_dir" "$allocation_base"; then
  wk_sid_lock_release "$WK_SID_BASE_LOCK_PATH" || true
  fail "a second allocator bypassed the live base lock"
fi
: > "$allocation_release"
wait "$allocation_holder" || fail "base allocation holder failed"
[ ! -e "$allocation_lock" ] || fail "base allocation lock remained after launch completion"
grep -Fq 'wk_sid_base_lock_acquire "$SID_DIR" "$requested_name"' "$ROOT/bin/wk-req" \
  || fail "wk-req does not acquire the base-wide allocation lock"
pass "[h] wk-req holds a base-wide lock from allocation through screen startup"

# Regression: sid台帳に残るbase-1を避け、wk-reqはbase-2を採番する
# (停止済み台帳名を選んで REFUSED になる不具合。2026-10-03)。
req_sid_base="req-sid-${token}"
req_sid_name="${req_sid_base}-2"
req_sid_home="$TEST_TMP/req-sid-home"
req_sid_registry="$req_sid_home/.local/share/wk-spawn/sid"
req_sid_spawn_base="$TEST_TMP/wk-spawn-sid-reservation"
req_sid_dir="$req_sid_spawn_base/requests"
req_sid_result_dir="$req_sid_spawn_base/results"
req_sid_marker="$TEST_TMP/req-sid-final-result"
req_sid_argv0="$TEST_TMP/req-sid-claude"
mkdir -p "$req_sid_registry" "$req_sid_dir" "$req_sid_result_dir"
printf 'legacy-or-malformed-is-still-reserved\n' > "$req_sid_registry/${req_sid_base}-1.sid"
TEST_SESSIONS+=("${PFX}${req_sid_name}")
SCREENDIR="$SID_SCREEN_DIR" start_fake_req_spawner "$req_sid_dir" "$req_sid_result_dir" "$req_sid_name" "$req_sid_base" "$good_dir" "$req_sid_argv0" "$req_sid_marker"
req_sid_stdout="$TEST_TMP/wk-req-sid-reservation.stdout"
req_sid_stderr="$TEST_TMP/wk-req-sid-reservation.stderr"
if ! HOME="$req_sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SPAWN_BASE="$req_sid_spawn_base" \
  WK_SCREEN="$SCREEN" WK_CLAUDE_BIN="$req_sid_argv0" \
  WK_REQUEST_TIMEOUT_SEC=5 WK_REQUEST_POLL_INTERVAL_SEC=0.05 \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$req_sid_base" "$good_dir" >"$req_sid_stdout" 2>"$req_sid_stderr"; then
  fail "wk-req did not skip a SID-registered name: $(<"$req_sid_stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake spawner failed for SID-reserved name"
TEST_SPAWNER_PID=""
[ -f "$req_sid_marker" ] || fail "wk-req SID-reservation request did not reach its final result"
req_sid_prefix="OK ${req_sid_name} ${req_dir_canonical} pid="
[[ "$(<"$req_sid_stdout")" == "$req_sid_prefix"* ]] || fail "wk-req did not allocate past the SID-registered name"
[ ! -s "$req_sid_stderr" ] || fail "wk-req SID-reservation wrote stderr: $(<"$req_sid_stderr")"
pass "wk-req skips SID registry names while allocating"

# Unit: bin/wk runs under `set -u` (bash 3.2 on macOS has no fix for the
# well-known "unbound variable" bug when expanding a zero-element array as
# "${arr[@]}"). The `restart` subcommand builds an optional --config-dir
# array this way before exec'ing wk-req, so both the empty and populated
# cases must expand safely without tripping nounset.
(
  set -u
  restart_config_args=()
  set -- "${restart_config_args[@]+"${restart_config_args[@]}"}"
  assert_eq "$#" "0"
  restart_config_args=(--config-dir "/tmp/example-config")
  set -- "${restart_config_args[@]+"${restart_config_args[@]}"}"
  assert_eq "$#" "2"
  assert_eq "$1" "--config-dir"
  assert_eq "$2" "/tmp/example-config"
)
pass "restart's optional --config-dir array expands safely under nounset (empty and populated)"

grep -Fq 'restart_config_args=()' "$ROOT/bin/wk" \
  && grep -Fq '"${restart_config_args[@]+"${restart_config_args[@]}"}"' "$ROOT/bin/wk" \
  || fail "wk restart must build/expand restart_config_args with the nounset-safe idiom"
pass "wk restart source uses the nounset-safe restart_config_args idiom"

# Integration: wk-req --suffix <yyy> allocates "<base>-N_yyy", forwards it plus
# "--base-name <base>" (not "--suffix ...") to the spawner, and returns the same
# deterministic OK proof.
suf_base="reqsuf-${token}"
suf_name="${suf_base}-1_qa"
suf_spawn_base="$TEST_TMP/wk-spawn-suffix"
suf_dir="$suf_spawn_base/requests"
suf_result_dir="$suf_spawn_base/results"
suf_marker="$TEST_TMP/reqsuf-final-result"
suf_argv0="$TEST_TMP/reqsuf-claude"
mkdir -p "$suf_dir" "$suf_result_dir"
TEST_SESSIONS+=("${PFX}${suf_name}")
start_fake_req_spawner "$suf_dir" "$suf_result_dir" "$suf_name" "$suf_base" "$good_dir" "$suf_argv0" "$suf_marker"
suf_stdout="$TEST_TMP/wk-req-suffix.stdout"
suf_stderr="$TEST_TMP/wk-req-suffix.stderr"
if ! WK_SPAWN_BASE="$suf_spawn_base" \
  WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$suf_argv0" \
  WK_REQUEST_TIMEOUT_SEC=5 \
  WK_REQUEST_POLL_INTERVAL_SEC=0.05 \
  WK_LAUNCH_TIMEOUT_SEC=4 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$suf_base" --suffix qa "$good_dir" >"$suf_stdout" 2>"$suf_stderr"; then
  fail "wk-req --suffix failed: $(<"$suf_stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake spawner failed for --suffix request"
TEST_SPAWNER_PID=""
[ -f "$suf_marker" ] || fail "wk-req --suffix returned before the final spawner result"
suf_output="$(<"$suf_stdout")"
suf_prefix="OK ${suf_name} ${req_dir_canonical} pid="
[[ "$suf_output" == "$suf_prefix"* ]] || fail "unexpected wk-req --suffix stdout: $(printf '%q' "$suf_output")"
pass "wk-req --suffix allocates <base>-N_yyy and returns deterministic proof"

# Integration: wk-req <base> WITHOUT --suffix and WITHOUT an explicit dir must keep
# behaving exactly as before(base-N auto-numbering via projects.conf alias lookup) -
# --suffix being optional must not change the no-suffix/no-dir path at all.
noSuf_base="reqplain-${token}"
noSuf_name="${noSuf_base}-1"
noSuf_conf="$TEST_TMP/reqplain-projects.conf"
printf '%s|%s|claude\n' "$noSuf_base" "$good_dir" > "$noSuf_conf"
noSuf_spawn_base="$TEST_TMP/wk-spawn-plain"
noSuf_req_dir="$noSuf_spawn_base/requests"
noSuf_result_dir="$noSuf_spawn_base/results"
noSuf_marker="$TEST_TMP/reqplain-final-result"
noSuf_argv0="$TEST_TMP/reqplain-claude"
mkdir -p "$noSuf_req_dir" "$noSuf_result_dir"
TEST_SESSIONS+=("${PFX}${noSuf_name}")
start_fake_req_spawner "$noSuf_req_dir" "$noSuf_result_dir" "$noSuf_name" "$noSuf_base" "$good_dir" "$noSuf_argv0" "$noSuf_marker"
noSuf_stdout="$TEST_TMP/wk-req-plain.stdout"
noSuf_stderr="$TEST_TMP/wk-req-plain.stderr"
if ! WK_SPAWN_BASE="$noSuf_spawn_base" \
  WK_PROJECTS_CONF="$noSuf_conf" \
  WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$noSuf_argv0" \
  WK_REQUEST_TIMEOUT_SEC=5 \
  WK_REQUEST_POLL_INTERVAL_SEC=0.05 \
  WK_LAUNCH_TIMEOUT_SEC=4 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$noSuf_base" >"$noSuf_stdout" 2>"$noSuf_stderr"; then
  fail "wk-req (no --suffix, no dir) failed: $(<"$noSuf_stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake spawner failed for no-suffix/no-dir request"
TEST_SPAWNER_PID=""
[ -f "$noSuf_marker" ] || fail "wk-req (no --suffix, no dir) returned before the final spawner result"
noSuf_output="$(<"$noSuf_stdout")"
# projects.conf経由のdir解決は dir_field をそのまま返す(cd+pwdでの正規化なし)ため、
# 比較対象も好き勝手に正規化していない $good_dir 自体にする。
noSuf_prefix="OK ${noSuf_name} ${good_dir} pid="
[[ "$noSuf_output" == "$noSuf_prefix"* ]] || fail "unexpected wk-req (no --suffix, no dir) stdout: $(printf '%q' "$noSuf_output")"
pass "wk-req without --suffix still auto-numbers <base>-N via projects.conf alias (dir omitted)"

# Integration: when --suffix's value itself contains a "-N_"-shaped substring
# AND a coincidentally-matching longer alias also happens to be registered,
# wk-req must still resolve via the requested base itself, not via resolve_dir's
# generic candidate-guessing over the final "<base>-N_<yyy>" string (which would
# prefer the longer, coincidental, but wrong candidate). wk-req now passes the
# known $requested_name straight to resolve_dir instead of re-deriving it from
# the allocated name, so this ambiguity never reaches the guessing fallback at
# all (2026-09 Codexレビューで3回目に検出した回帰).
ambig_base="reqambig-${token}"
ambig_suffix="review-2_qa"
ambig_name="${ambig_base}-1_${ambig_suffix}"
ambig_conf="$TEST_TMP/reqambig-projects.conf"
ambig_wrong_dir="$TEST_TMP/reqambig-wrong"
mkdir -p "$ambig_wrong_dir"
{
  printf '%s|%s|claude\n' "$ambig_base" "$good_dir"
  printf '%s|%s|claude\n' "${ambig_base}-1_review" "$ambig_wrong_dir"
} > "$ambig_conf"
ambig_spawn_base="$TEST_TMP/wk-spawn-ambig"
ambig_req_dir="$ambig_spawn_base/requests"
ambig_result_dir="$ambig_spawn_base/results"
ambig_marker="$TEST_TMP/reqambig-final-result"
ambig_argv0="$TEST_TMP/reqambig-claude"
mkdir -p "$ambig_req_dir" "$ambig_result_dir"
TEST_SESSIONS+=("${PFX}${ambig_name}")
start_fake_req_spawner "$ambig_req_dir" "$ambig_result_dir" "$ambig_name" "$ambig_base" "$good_dir" "$ambig_argv0" "$ambig_marker"
ambig_stdout="$TEST_TMP/wk-req-ambig.stdout"
ambig_stderr="$TEST_TMP/wk-req-ambig.stderr"
if ! WK_SPAWN_BASE="$ambig_spawn_base" \
  WK_PROJECTS_CONF="$ambig_conf" \
  WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ambig_argv0" \
  WK_REQUEST_TIMEOUT_SEC=5 \
  WK_REQUEST_POLL_INTERVAL_SEC=0.05 \
  WK_LAUNCH_TIMEOUT_SEC=4 \
  WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$ambig_base" --suffix "$ambig_suffix" >"$ambig_stdout" 2>"$ambig_stderr"; then
  fail "wk-req --suffix with a coincidentally-ambiguous alias failed: $(<"$ambig_stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake spawner failed for the ambiguous-suffix request"
TEST_SPAWNER_PID=""
[ -f "$ambig_marker" ] || fail "wk-req --suffix (ambiguous) returned before the final spawner result"
ambig_output="$(<"$ambig_stdout")"
ambig_prefix="OK ${ambig_name} ${good_dir} pid="
[[ "$ambig_output" == "$ambig_prefix"* ]] || fail "unexpected wk-req --suffix (ambiguous) stdout: $(printf '%q' "$ambig_output")"
pass "wk-req --suffix resolves via the known base, not a coincidentally-matching longer alias"

# Unit: --suffix must be validated up front (before any dir/spawner round-trip),
# not silently accepted and only discovered to be wrong later. These 4 cases were
# repeatedly flagged as minor findings across the Codexレビューループ.
val_base="reqval-${token}"

val_empty_stdout="$TEST_TMP/wk-req-suffix-empty.stdout"
val_empty_stderr="$TEST_TMP/wk-req-suffix-empty.stderr"
if WK_SCREEN="$SCREEN" "$ROOT/bin/wk-req" "$val_base" --suffix '' >"$val_empty_stdout" 2>"$val_empty_stderr"; then
  fail "wk-req --suffix '' unexpectedly succeeded"
fi
[ ! -s "$val_empty_stdout" ] || fail "wk-req --suffix '' wrote stdout: $(<"$val_empty_stdout")"
assert_eq "$(<"$val_empty_stderr")" "FAIL $val_base - --suffix の値が空です"
pass "wk-req rejects an empty --suffix value instead of silently allocating without one"

val_flag_stdout="$TEST_TMP/wk-req-suffix-flag.stdout"
val_flag_stderr="$TEST_TMP/wk-req-suffix-flag.stderr"
if WK_SCREEN="$SCREEN" "$ROOT/bin/wk-req" "$val_base" --suffix --auto >"$val_flag_stdout" 2>"$val_flag_stderr"; then
  fail "wk-req --suffix --auto unexpectedly succeeded"
fi
[ ! -s "$val_flag_stdout" ] || fail "wk-req --suffix --auto wrote stdout: $(<"$val_flag_stdout")"
assert_eq "$(<"$val_flag_stderr")" "FAIL $val_base - --suffix の値 '--auto' はフラグのように見えます(値の指定漏れではありませんか)"
pass "wk-req rejects --suffix followed by another flag instead of swallowing it as the value"

val_char_stdout="$TEST_TMP/wk-req-suffix-char.stdout"
val_char_stderr="$TEST_TMP/wk-req-suffix-char.stderr"
if WK_SCREEN="$SCREEN" "$ROOT/bin/wk-req" "$val_base" --suffix 'qa.v2' >"$val_char_stdout" 2>"$val_char_stderr"; then
  fail "wk-req --suffix qa.v2 unexpectedly succeeded"
fi
[ ! -s "$val_char_stdout" ] || fail "wk-req --suffix qa.v2 wrote stdout: $(<"$val_char_stdout")"
assert_eq "$(<"$val_char_stderr")" "FAIL $val_base - --suffix の値 'qa.v2' に使用できない文字が含まれています(英数字・_・-のみ)"
pass "wk-req rejects a --suffix value outside the spawner's allowed charset up front"

val_exact_stdout="$TEST_TMP/wk-req-suffix-exact.stdout"
val_exact_stderr="$TEST_TMP/wk-req-suffix-exact.stderr"
if WK_SCREEN="$SCREEN" "$ROOT/bin/wk-req" "$val_base" --exact-name --suffix qa >"$val_exact_stdout" 2>"$val_exact_stderr"; then
  fail "wk-req --exact-name --suffix unexpectedly succeeded"
fi
[ ! -s "$val_exact_stdout" ] || fail "wk-req --exact-name --suffix wrote stdout: $(<"$val_exact_stdout")"
assert_eq "$(<"$val_exact_stderr")" "FAIL $val_base - --exact-name と --suffix は併用できません"
pass "wk-req rejects --exact-name combined with --suffix instead of silently dropping the suffix"

# SID registry regression suite.  Use a separate HOME and exact names so these
# checks exercise the real launch path without touching a developer registry.
sid_home="$TEST_TMP/sid-home"
sid_name="sid-${token}-1"
sid_dir="$sid_home/.local/share/wk-spawn/sid"
sid_good_dir="$(cd "$good_dir" && pwd -P)"
sid_enc=$(wk_encode_project_key "$sid_good_dir")
sid_pdir="$sid_home/.claude/projects/$sid_enc"
mkdir -p "$sid_pdir"
printf '{"type":"user"}\n' > "$sid_pdir/sid-A.jsonl"
printf '{"type":"user"}\n' > "$sid_pdir/sid-B.jsonl"
printf '{"type":"user"}\n' > "$sid_pdir/sid-D.jsonl"

run_sid_new() { # args after logical name; always use the isolated fake Claude
  HOME="$sid_home" \
    SCREENDIR="$SID_SCREEN_DIR" \
    WK_SCREEN="$SCREEN" \
    WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" \
    WK_STATE_HOOKS=0 \
    WK_LAUNCH_TIMEOUT_SEC=4 \
    WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
    "$ROOT/bin/wk" new "$sid_name" "$@" "$sid_good_dir"
}

stop_sid_screen() {
  SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_name}" -X quit >/dev/null 2>&1 || true
  sleep 0.1
}

wait_for_sid_screen_name() { # $1=full screen name in the isolated SID socket dir
  local full_name="$1" n=0
  while [ "$n" -lt 40 ]; do
    SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -ls 2>/dev/null | awk -v target="$full_name" '
      $1 ~ /^[0-9]+\./ { n=$1; sub(/^[0-9]+\./, "", n); if (n == target) found=1 }
      END { exit(found ? 0 : 1) }
    ' && return 0
    n=$((n + 1))
    sleep 0.05
  done
  return 1
}

# 1. First publication preserves the four legacy fields and adds binding_id.
sid_first_stdout="$TEST_TMP/sid-first.stdout"
sid_first_stderr="$TEST_TMP/sid-first.stderr"
run_sid_new --resume sid-A >"$sid_first_stdout" 2>"$sid_first_stderr" \
  || fail "initial SID spawn failed: $(<"$sid_first_stderr")"
assert_eq "$(cut -f1-4 "$sid_dir/$sid_name.sid")" $'sid-A\t'"$sid_good_dir"$'\t-\t'
sid_first_binding=$(cut -f5 "$sid_dir/$sid_name.sid")
[ -n "$sid_first_binding" ] || fail "initial SID pointer omitted binding_id"
[ ! -s "$sid_first_stderr" ] || fail "initial SID spawn wrote stderr: $(<"$sid_first_stderr")"

# Integration: `wk new` must also populate the legacy PID ledger
# (~/.cache/rc/sids/<name>.pid) that rc_dispatch_task_reminder.py resolves kill/down
# targets from, with the screen server pid (not the fake-claude descendant's pid).
sid_screen_pid=$(SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -ls 2>/dev/null | awk -v target="${PFX}${sid_name}" '
  $1 ~ /^[0-9]+\./ { n=$1; sub(/^[0-9]+\./, "", n); if (n == target) { p=$1; sub(/\..*/, "", p); print p; exit } }
')
[ -n "$sid_screen_pid" ] || fail "could not resolve screen server pid for ${PFX}${sid_name}"
sid_legacy_pid_file="$sid_home/.cache/rc/sids/$sid_name.pid"
[ -s "$sid_legacy_pid_file" ] || fail "wk new did not write legacy pid ledger: $sid_legacy_pid_file"
assert_eq "$(awk 'END{print NR}' "$sid_legacy_pid_file")" "1"
assert_eq "$(cut -f1 "$sid_legacy_pid_file")" "$sid_screen_pid"
pass "wk new writes the legacy pid ledger with the screen server pid"

stop_sid_screen
pass "SID first spawn atomically writes four compatible fields plus binding_id"

# [b] Every successful launch has an immutable binding-keyed record.  Its first
# five fields match the pointer and a colliding binding refuses replacement.
sid_first_generation=$(wk_sid_current_generation "$sid_dir" "$sid_name") \
  || fail "initial launch did not create a current generation"
sid_first_generation_file=$(wk_sid_binding_path "$sid_dir" "$sid_first_generation")
assert_eq "$(cut -f1-5 "$sid_first_generation_file")" "$(<"$sid_dir/$sid_name.sid")"
assert_eq "$(cut -f6 "$sid_first_generation_file")" "$sid_name"
sid_first_generation_before="$(<"$sid_first_generation_file")"
if wk_sid_binding_create "$sid_dir" "$sid_name" "$sid_first_generation" "different" "$sid_good_dir" "-" "collision"; then
  fail "existing generation was overwritten"
else
  sid_generation_collision_rc=$?
fi
assert_eq "$sid_generation_collision_rc" "2"
assert_eq "$(<"$sid_first_generation_file")" "$sid_first_generation_before"
pass "[b] binding-keyed immutable records refuse collisions"

# [d] The spawner's acceptance predicate requires the current pointer to match
# an immutable generation; a same-name pointer with another SID is rejected.
spawner_verify_dir="$TEST_TMP/spawner-generation-verify"
spawner_verify_name="spawner-verify-${token}"
mkdir -p "$spawner_verify_dir"
wk_sid_generation_create "$spawner_verify_dir" "$spawner_verify_name" "expected" "sid-expected" "$sid_good_dir" "-" "launch" \
  || fail "could not seed spawner generation verification"
wk_sid_publish_atomic "$spawner_verify_dir" "$spawner_verify_name" "sid-expected" "$sid_good_dir" "-" "launch" \
  || fail "could not seed matching spawner pointer"
wk_sid_generation_matches_current "$spawner_verify_dir" "$spawner_verify_name" "expected" \
  || fail "matching generation/pointer was rejected"
wk_sid_publish_atomic "$spawner_verify_dir" "$spawner_verify_name" "sid-expected" "$sid_good_dir" "-" "resume-launch" \
  || fail "could not refresh matching spawner pointer launch metadata"
wk_sid_generation_matches_current "$spawner_verify_dir" "$spawner_verify_name" "expected" \
  || fail "pointer launch refresh broke its immutable generation binding"
wk_sid_publish_atomic "$spawner_verify_dir" "$spawner_verify_name" "sid-other" "$sid_good_dir" "-" "launch" \
  || fail "could not seed mismatching spawner pointer"
if wk_sid_generation_matches_current "$spawner_verify_dir" "$spawner_verify_name" "expected"; then
  fail "same-name but different-SID pointer passed generation verification"
fi
grep -Fq 'wk_sid_generation_matches_current "$SID_DIR" "$name" "$generation"' "$ROOT/bin/wk-spawner.sh" \
  || fail "wk-spawner does not enforce generation matching"
pass "[d] spawner acceptance verifies the expected generation SID"

# [g] wk sessions includes append-only SID generations with their timestamp in
# the existing date/SID/label row format, even when the screen has stopped.
sid_sessions_output="$TEST_TMP/sid-sessions.out"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  "$ROOT/bin/wk" sessions "$sid_name" "$sid_good_dir" --all > "$sid_sessions_output" \
  || fail "wk sessions rejected a generated SID ledger"
grep -Fq "sid-A  (sid generation)" "$sid_sessions_output" \
  || fail "wk sessions omitted the historical generation SID"
grep -Fq "sid世代:$sid_first_generation" "$sid_sessions_output" \
  || fail "wk sessions omitted the generation identifier/date row"
generation_only_dir="$TEST_TMP/generation-only-dir"
generation_only_name="generation-only-${token}"
mkdir -p "$generation_only_dir"
generation_only_dir=$(cd "$generation_only_dir" && pwd -P)
wk_sid_generation_create "$sid_dir" "$generation_only_name" "history" "sid-history-only" "$generation_only_dir" "-" "old-launch" \
  || fail "could not seed generation-only sessions history"
wk_sid_publish_atomic "$sid_dir" "$generation_only_name" "sid-history-only" "$generation_only_dir" "-" "old-launch" \
  || fail "could not seed generation-only current pointer"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  "$ROOT/bin/wk" sessions "$generation_only_name" "$generation_only_dir" --all > "$TEST_TMP/generation-only-sessions.out" \
  || fail "wk sessions rejected generation history without a transcript directory"
grep -Fq "sid-history-only  (sid generation)" "$TEST_TMP/generation-only-sessions.out" \
  || fail "wk sessions omitted generation history after transcript removal"
pass "[g] wk sessions lists historical SID generations with dates"

# Regression: restart must derive its transcript directory from the physical
# path, even when the caller supplies a symbolic-link spelling of that dir.
# Claude Code writes the project key from its physical cwd, so using the link
# text here would otherwise make restart falsely report the SID as expired.
restart_link_name="restart-link-${token}-1"
restart_link_real="$TEST_TMP/restart-link-real"
restart_link_dir="$TEST_TMP/restart-link"
restart_link_sid="33333333-3333-4333-8333-333333333333"
mkdir -p "$restart_link_real" "$TEST_TMP/restart-link-bin"
ln -s "$restart_link_real" "$restart_link_dir"
restart_link_physical=$(cd "$restart_link_dir" && pwd -P)
restart_link_enc=$(wk_encode_project_key "$restart_link_physical")
mkdir -p "$sid_home/.claude/projects/$restart_link_enc" "$sid_dir"
printf '{"type":"user"}\n' > "$sid_home/.claude/projects/$restart_link_enc/$restart_link_sid.jsonl"
wk_sid_publish_atomic "$sid_dir" "$restart_link_name" "$restart_link_sid" "$restart_link_physical" "-" "known-launch" \
  || fail "could not seed restart symlink SID record"
restart_link_lock="$sid_dir/.locks/$restart_link_name.lock"
printf '%s\n' '#!/bin/bash' \
  '[ "${WK_LIFECYCLE_LOCK_HELD:-0}" = "1" ] || exit 91' \
  '[ -d "$WK_TEST_RESTART_LOCK" ] || exit 92' \
  'printf "%s\n" "$*"' > "$TEST_TMP/restart-link-bin/wk-req"
chmod +x "$TEST_TMP/restart-link-bin/wk-req"
restart_link_stdout="$TEST_TMP/restart-link.stdout"
restart_link_stderr="$TEST_TMP/restart-link.stderr"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" WK_TEST_RESTART_LOCK="$restart_link_lock" PATH="$TEST_TMP/restart-link-bin:$PATH" \
  "$ROOT/bin/wk" restart "$restart_link_name" "$restart_link_dir" >"$restart_link_stdout" 2>"$restart_link_stderr" \
  || fail "restart rejected a SID stored below the physical symlink target: $(<"$restart_link_stderr")"
grep -Fqx -- "$restart_link_name --exact-name --resume $restart_link_sid --agent claude $restart_link_physical" "$restart_link_stdout" \
  || fail "restart did not forward the physical symlink target: $(<"$restart_link_stdout")"
[ ! -s "$restart_link_stderr" ] || fail "restart symlink regression wrote stderr: $(<"$restart_link_stderr")"
[ ! -e "$restart_link_lock" ] || fail "restart left its lifecycle lock after resume completion"
pass "[c] restart holds the shared name lifecycle lock through resume completion"

# kill recovers a missing binding only from the project transcript whose
# embedded logical name matches; this starts a screen directly, as a human
# `wk new` can.
kill_sid_name="kill-sid-${token}-1"
kill_sid_id="11111111-1111-4111-8111-111111111111"
kill_sid_pdir="$sid_home/.claude/projects/$sid_enc"
kill_sid_jsonl="$kill_sid_pdir/$kill_sid_id.jsonl"
printf '{"type":"user"}\n' > "$kill_sid_jsonl"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -U -dmS "${PFX}${kill_sid_name}" bash -lc "cd '$sid_good_dir' && WK_TEST_SESSION_JSONL='$kill_sid_jsonl' exec '$ROOT/tests/fixtures/fake-claude.sh' --name '$kill_sid_name'"
TEST_SESSIONS+=("${PFX}${kill_sid_name}")
wait_for_sid_screen_name "${PFX}${kill_sid_name}" || fail "kill recovery screen did not appear"
kill_sid_output="$TEST_TMP/kill-sid.stdout"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" \
  "$ROOT/bin/wk" kill --hard "$kill_sid_name" > "$kill_sid_output" \
  || fail "kill recovery failed: $(<"$kill_sid_output")"
grep -Fq "sid回収成功: $kill_sid_id" "$kill_sid_output" || fail "kill did not report SID recovery: $(<"$kill_sid_output")"
assert_eq "$(cut -f1 "$sid_dir/$kill_sid_name.sid")" "$kill_sid_id"
kill_sid_record_dir="$(cut -f2 "$sid_dir/$kill_sid_name.sid")"
[ "$kill_sid_record_dir" -ef "$sid_good_dir" ] || fail "kill recovery recorded a different working directory"
pass "kill recovers a missing SID only from matching transcript metadata"
kill_sid_generation="$(wk_sid_current_generation "$sid_dir" "$kill_sid_name")" \
  || fail "kill recovery did not publish a matching immutable generation"
[ -f "$sid_dir/generations/$kill_sid_generation.sid" ] \
  || fail "kill recovery generation file is missing"
wk_sid_generation_matches_current "$sid_dir" "$kill_sid_name" "$kill_sid_generation" \
  || fail "kill recovery generation does not match its current SID pointer"
pass "kill recovery records and verifies an immutable SID generation"

# An already valid record is left untouched before the kill is performed.
kill_noop_name="kill-noop-${token}-1"
kill_noop_id="22222222-2222-4222-8222-222222222222"
printf '{"type":"user"}\n' > "$kill_sid_pdir/$kill_noop_id.jsonl"
mkdir -p "$sid_dir"
wk_sid_publish_atomic "$sid_dir" "$kill_noop_name" "$kill_noop_id" "$sid_good_dir" "-" "known-launch" \
  || fail "could not seed valid kill SID record"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -U -dmS "${PFX}${kill_noop_name}" bash -lc "cd '$sid_good_dir' && exec '$ROOT/tests/fixtures/fake-claude.sh'"
TEST_SESSIONS+=("${PFX}${kill_noop_name}")
wait_for_sid_screen_name "${PFX}${kill_noop_name}" || fail "kill no-op screen did not appear"
kill_noop_output="$TEST_TMP/kill-noop.stdout"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" \
  "$ROOT/bin/wk" kill --hard "$kill_noop_name" > "$kill_noop_output" \
  || fail "kill with valid SID failed: $(<"$kill_noop_output")"
grep -Fq "sid回収不要（有効な台帳あり: ${kill_noop_id}）" "$kill_noop_output" || fail "kill did not report valid SID no-op"
assert_eq "$(<"$sid_dir/$kill_noop_name.sid")" "$kill_noop_id"$'\t'"$sid_good_dir"$'\t-\tknown-launch'
pass "kill leaves an existing valid SID binding untouched"

# A launch that never creates a new transcript must fail closed: pre-existing
# jsonl files are not candidates, and no sid record may be published.
sid_detect_name="sid-detect-${token}-1"
TEST_SESSIONS+=("${PFX}${sid_detect_name}")
sid_detect_stdout="$TEST_TMP/sid-detect.stdout"
sid_detect_stderr="$TEST_TMP/sid-detect.stderr"
if HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  WK_SID_DETECT_TIMEOUT_SEC=0 "$ROOT/bin/wk" new "$sid_detect_name" "$sid_good_dir" \
  >"$sid_detect_stdout" 2>"$sid_detect_stderr"; then
  fail "new transcript detection timeout unexpectedly succeeded"
fi
[ ! -e "$sid_dir/$sid_detect_name.sid" ] || fail "new transcript detection timeout wrote a sid record"
grep -Fq '新規jsonlからsession idを0秒以内に特定できません' "$sid_detect_stderr" \
  || fail "new transcript detection timeout lacked a clear diagnostic"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_detect_name}" -X quit >/dev/null 2>&1 || true
pass "new transcript detection timeout leaves the sid registry untouched"

# Multiple post-launch files may appear in the same project directory.  Only
# the UUID transcript whose embedded logical name matches this launch is valid.
sid_open_name="sid-open-${token}-1"
sid_open_actual="ffffffff-ffff-4fff-8fff-ffffffffffff"
sid_open_decoy="00000000-0000-4000-8000-000000000000"
sid_open_actual_file="$sid_pdir/$sid_open_actual.jsonl"
sid_open_decoy_file="$sid_pdir/$sid_open_decoy.jsonl"
TEST_SESSIONS+=("${PFX}${sid_open_name}")
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_TEST_SESSION_JSONL="$sid_open_actual_file" WK_TEST_DECOY_JSONL="$sid_open_decoy_file" \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  WK_SID_DETECT_TIMEOUT_SEC=4 WK_SID_DETECT_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_open_name" "$sid_good_dir" \
  >"$TEST_TMP/sid-open.stdout" 2>"$TEST_TMP/sid-open.stderr" \
  || fail "name-matched transcript detection failed: $(<"$TEST_TMP/sid-open.stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_open_name.sid")" "$sid_open_actual"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_open_name}" -X quit >/dev/null 2>&1 || true
pass "fresh launch selects only the transcript with its logical name"

# --continue deliberately reuses an existing transcript.  It must use the
# embedded logical name but must not require that JSONL to have appeared after
# launch as fresh/fork launches do.
sid_continue_name="sid-continue-${token}-1"
sid_continue_id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
sid_continue_file="$sid_pdir/$sid_continue_id.jsonl"
printf '{"type":"user"}\n' > "$sid_continue_file"
TEST_SESSIONS+=("${PFX}${sid_continue_name}")
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_TEST_SESSION_JSONL="$sid_continue_file" \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  WK_SID_DETECT_TIMEOUT_SEC=0 WK_SID_DETECT_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_continue_name" --continue "$sid_good_dir" \
  >"$TEST_TMP/sid-continue.stdout" 2>"$TEST_TMP/sid-continue.stderr" \
  || fail "--continue rejected its existing name-matched transcript: $(<"$TEST_TMP/sid-continue.stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_continue_name.sid")" "$sid_continue_id"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_continue_name}" -X quit >/dev/null 2>&1 || true
pass "--continue preserves the existing transcript SID identified by logical name"

# --resume renders the folder trust dialog only after loading the conversation, so
# the first dialog check sees nothing. wk must keep checking for a while (the sid is
# already known, so the transcript-detection retry loop is skipped for --resume).
sid_dialog_name="sid-dialog-${token}-1"
sid_dialog_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd"
sid_dialog_file="$sid_pdir/$sid_dialog_id.jsonl"
sid_dialog_answer="$TEST_TMP/sid-dialog.answer"
printf '{"type":"user"}\n' > "$sid_dialog_file"
TEST_SESSIONS+=("${PFX}${sid_dialog_name}")
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_TEST_SESSION_JSONL="$sid_dialog_file" \
  WK_TEST_DELAYED_TRUST_DIALOG_SEC=3 WK_TEST_DIALOG_ANSWER_FILE="$sid_dialog_answer" \
  WK_LAUNCH_TIMEOUT_SEC=10 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_dialog_name" --exact-name --resume "$sid_dialog_id" "$sid_good_dir" \
  >"$TEST_TMP/sid-dialog.stdout" 2>"$TEST_TMP/sid-dialog.stderr" \
  || fail "--resume with a delayed trust dialog failed: $(<"$TEST_TMP/sid-dialog.stderr")"
cat "$TEST_TMP/sid-dialog.stdout" "$TEST_TMP/sid-dialog.stderr" | grep -Fq 'auto-dismissed: folder trust dialog' \
  || fail "--resume did not auto-dismiss the delayed trust dialog: $(cat "$TEST_TMP/sid-dialog.stdout" "$TEST_TMP/sid-dialog.stderr")"
[ -f "$sid_dialog_answer" ] || fail "--resume never answered the delayed trust dialog"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_dialog_name}" -X quit >/dev/null 2>&1 || true
pass "--resume keeps retrying known-dialog auto-dismissal after a delayed render"

# Matching metadata in more than one candidate must fail closed instead of
# choosing by mtime or directory order.
sid_ambiguous_name="sid-ambiguous-${token}-1"
sid_ambiguous_a="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
sid_ambiguous_b="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
printf '{"type":"custom-title","customTitle":"%s","sessionId":"%s"}\n' \
  "$sid_ambiguous_name" "$sid_ambiguous_a" > "$sid_pdir/$sid_ambiguous_a.jsonl"
printf '{"type":"agent-name","agentName":"%s","sessionId":"%s"}\n' \
  "$sid_ambiguous_name" "$sid_ambiguous_b" > "$sid_pdir/$sid_ambiguous_b.jsonl"
if HOME="$sid_home" wk_session_jsonl_for_name "$sid_good_dir" "$sid_ambiguous_name" "" 0 "$sid_home/.claude" \
  > "$TEST_TMP/sid-ambiguous.stdout"; then
  fail "multiple name-matched transcripts unexpectedly resolved"
else
  sid_ambiguous_rc=$?
fi
assert_eq "$sid_ambiguous_rc" "2"
[ ! -s "$TEST_TMP/sid-ambiguous.stdout" ] || fail "ambiguous transcript lookup wrote stdout"
pass "multiple transcripts with the same logical name remain ambiguous"

# 2. A different valid binding refuses before a screen is started and keeps the
# registry byte-identical.
sid_before="$(<"$sid_dir/$sid_name.sid")"
sid_refuse_stdout="$TEST_TMP/sid-refuse.stdout"
sid_refuse_stderr="$TEST_TMP/sid-refuse.stderr"
if run_sid_new >"$sid_refuse_stdout" 2>"$sid_refuse_stderr"; then
  fail "different SID launch unexpectedly succeeded"
else
  sid_refuse_rc=$?
fi
assert_eq "$sid_refuse_rc" "2"
assert_eq "$(<"$sid_dir/$sid_name.sid")" "$sid_before"
grep -Fq 'REFUSED' "$sid_refuse_stderr" || fail "different SID refusal lacked a clear diagnostic"
if SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -ls 2>/dev/null | grep -q "\.wk-$sid_name[[:space:]]"; then
  fail "different SID refusal created a screen"
fi
pass "different valid SID is refused before launch and registry remains unchanged"

# 3. Explicitly resuming the registered SID is the idempotent path.
sid_same_stderr="$TEST_TMP/sid-same.stderr"
run_sid_new --resume sid-A >"$TEST_TMP/sid-same.stdout" 2>"$sid_same_stderr" \
  || fail "same SID resume failed: $(<"$sid_same_stderr")"
assert_eq "$(<"$sid_dir/$sid_name.sid")" "$sid_before"
if find "$sid_dir" -name "$sid_name.sid.conflict-*" -print -quit | grep -q .; then
  fail "same SID resume created a conflict backup"
fi
stop_sid_screen
pass "same SID resume is idempotent without a conflict backup"

# Regression: wk restart must reconnect a current SID without appending a
# duplicate generation.  Route its wk-req handoff back into the real `wk new`
# path while preserving the lifecycle lock that restart already owns.
restart_resume_bin="$TEST_TMP/restart-resume-bin"
mkdir -p "$restart_resume_bin"
printf '%s\n' '#!/bin/bash' \
  'set -euo pipefail' \
  'name="$1"' \
  'shift' \
  'exec "$WK_TEST_WK_ROOT/bin/wk" new "$name" --lifecycle-lock-held "$@"' \
  > "$restart_resume_bin/wk-req"
chmod +x "$restart_resume_bin/wk-req"
sid_generations_before=$(find "$sid_dir/generations" -maxdepth 1 -type f | wc -l | tr -d ' ')
sid_binding_before_restart=$(cut -f5 "$sid_dir/$sid_name.sid")
TEST_SESSIONS+=("${PFX}${sid_name}")
for restart_attempt in 1 2; do
  HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
    WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_DIR="$TEST_TMP/restart-state" \
    WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
    WK_TEST_WK_ROOT="$ROOT" PATH="$restart_resume_bin:$PATH" \
    "$ROOT/bin/wk" restart "$sid_name" "$sid_good_dir" \
    >"$TEST_TMP/sid-restart-${restart_attempt}.stdout" \
    2>"$TEST_TMP/sid-restart-${restart_attempt}.stderr" \
    || fail "same SID restart ${restart_attempt} failed: $(<"$TEST_TMP/sid-restart-${restart_attempt}.stderr")"
done
sid_generations_after=$(find "$sid_dir/generations" -maxdepth 1 -type f | wc -l | tr -d ' ')
assert_eq "$sid_generations_after" "$sid_generations_before"
assert_eq "$(cut -f5 "$sid_dir/$sid_name.sid")" "$sid_binding_before_restart"
pass "two same-SID restarts preserve binding_id and do not append records"
stop_sid_screen

# Regression: a manual same-SID resume may deliberately target another
# directory.  It is a new durable binding, so archive the old pointer, append
# a generation, and publish the requested physical directory instead of
# silently retaining the old value.
sid_resume_new_dir="$TEST_TMP/sid-resume-new-dir"
mkdir -p "$sid_resume_new_dir"
sid_resume_new_dir=$(cd "$sid_resume_new_dir" && pwd -P)
sid_generations_before=$(find "$sid_dir/generations" -maxdepth 1 -type f | wc -l | tr -d ' ')
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_name" --resume sid-A "$sid_resume_new_dir" \
  >"$TEST_TMP/sid-resume-new-dir.stdout" 2>"$TEST_TMP/sid-resume-new-dir.stderr" \
  || fail "same SID resume with a different dir failed: $(<"$TEST_TMP/sid-resume-new-dir.stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_name.sid")" "sid-A"
assert_eq "$(cut -f2 "$sid_dir/$sid_name.sid")" "$sid_resume_new_dir"
assert_eq "$(cut -f3 "$sid_dir/$sid_name.sid")" "-"
sid_resume_new_generation=$(wk_sid_current_generation "$sid_dir" "$sid_name") \
  || fail "same SID resume with a different dir did not create a current generation"
[ "$sid_resume_new_generation" != "$sid_first_generation" ] \
  || fail "same SID resume with a different dir reused the old generation"
sid_resume_new_generation_file=$(wk_sid_generation_path "$sid_dir" "$sid_name" "$sid_resume_new_generation")
assert_eq "$(cut -f1-5 "$sid_resume_new_generation_file")" "$(<"$sid_dir/$sid_name.sid")"
sid_generations_after=$(find "$sid_dir/generations" -maxdepth 1 -type f | wc -l | tr -d ' ')
assert_eq "$sid_generations_after" "$((sid_generations_before + 2))"
stop_sid_screen
pass "same SID resume with a different dir appends a generation and updates the pointer"

# The restart pointer has a new volatile launch value; use its exact current
# bytes as the baseline for the following intentional-replacement assertions.
sid_before="$(<"$sid_dir/$sid_name.sid")"
sid_before_binding=$(cut -f5 "$sid_dir/$sid_name.sid")

# 4. Intentional replacement retains an exact old-record backup and exposes
# both identities in stderr.
sid_replace_stderr="$TEST_TMP/sid-replace.stderr"
run_sid_new --resume sid-B --replace-sid >"$TEST_TMP/sid-replace.stdout" 2>"$sid_replace_stderr" \
  || fail "--replace-sid launch failed: $(<"$sid_replace_stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_name.sid")" "sid-B"
sid_backup="$(find "$sid_dir" -name "$sid_name.sid.conflict-*" -type f -print -quit)"
[ -n "$sid_backup" ] || fail "--replace-sid did not preserve a conflict backup"
assert_eq "$(<"$sid_backup")" "$sid_before"
grep -Fq 'SID-REPLACED' "$sid_replace_stderr" || fail "--replace-sid warning missing"
grep -Fq 'sid-A' "$sid_replace_stderr" || fail "replacement warning omitted old SID"
grep -Fq 'sid-B' "$sid_replace_stderr" || fail "replacement warning omitted new SID"
stop_sid_screen
pass "--replace-sid replaces only with an exact backup and diagnostic"

# [a] The exact pointer snapshot and its prior immutable binding both remain.
sid_previous_binding_file=$(wk_sid_binding_path "$sid_dir" "$sid_before_binding")
[ -f "$sid_previous_binding_file" ] || fail "previous immutable binding disappeared during replacement"
assert_eq "$(cut -f1 "$sid_previous_binding_file")" "sid-A"
sid_binding_snapshot=""
for sid_binding_snapshot_candidate in "$sid_dir/generations/$sid_before_binding".record-*.sid; do
  [ -f "$sid_binding_snapshot_candidate" ] || continue
  if [ "$(<"$sid_binding_snapshot_candidate")" = "$sid_before" ]; then
    sid_binding_snapshot="$sid_binding_snapshot_candidate"
    break
  fi
done
[ -n "$sid_binding_snapshot" ] || fail "exact pre-replacement pointer snapshot is missing"
pass "[a] replacement preserves exact pointer snapshot and prior immutable binding"

# Reusing the display name must not leak the previous incarnation by default.
sid_sessions_current="$TEST_TMP/sid-sessions-current.out"
sid_sessions_history="$TEST_TMP/sid-sessions-history.out"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  "$ROOT/bin/wk" sessions "$sid_name" "$sid_good_dir" > "$sid_sessions_current" \
  || fail "current-binding sessions listing failed"
grep -Fq "sid-B" "$sid_sessions_current" || fail "default sessions omitted current binding"
if grep -Fq "sid-A" "$sid_sessions_current"; then
  fail "default sessions mixed a previous display-name binding"
fi
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  "$ROOT/bin/wk" sessions "$sid_name" "$sid_good_dir" --history > "$sid_sessions_history" \
  || fail "historical sessions listing failed"
grep -Fq "sid-A" "$sid_sessions_history" || fail "--history omitted previous binding"
grep -Fq "sid-B" "$sid_sessions_history" || fail "--history omitted current binding"
pass "reused display names default to current binding and --history includes both"

# 5. A conclusively missing old JSONL is stale (backup + warning), while a
# malformed record remains fail-closed.
printf 'sid-C\t%s\t-\told-launch\n' "$sid_good_dir" > "$sid_dir/$sid_name.sid"
sid_stale_stderr="$TEST_TMP/sid-stale.stderr"
run_sid_new --resume sid-D >"$TEST_TMP/sid-stale.stdout" 2>"$sid_stale_stderr" \
  || fail "stale SID replacement failed: $(<"$sid_stale_stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_name.sid")" "sid-D"
grep -Fq 'STALE-SID-REPLACED' "$sid_stale_stderr" || fail "stale replacement warning missing"
stop_sid_screen
sid_malformed_before='not-a-sid-record'
printf '%s\n' "$sid_malformed_before" > "$sid_dir/$sid_name.sid"
if run_sid_new --resume sid-D >"$TEST_TMP/sid-malformed.stdout" 2>"$TEST_TMP/sid-malformed.stderr"; then
  fail "malformed SID record unexpectedly launched"
fi
assert_eq "$(<"$sid_dir/$sid_name.sid")" "$sid_malformed_before"
grep -Fq 'cannot be safely resolved' "$TEST_TMP/sid-malformed.stderr" || fail "malformed SID was not fail-closed"
if run_sid_new --resume sid-D --replace-sid >"$TEST_TMP/sid-malformed-replace.stdout" 2>"$TEST_TMP/sid-malformed-replace.stderr"; then
  fail "--replace-sid unexpectedly overwrote a malformed SID record"
fi
assert_eq "$(<"$sid_dir/$sid_name.sid")" "$sid_malformed_before"
pass "stale SID is backed up but malformed SID is never overwritten"

# 旧2列は推測でvalid/staleにせずlegacyとして扱う。通常起動は従来どおり安全側で
# 拒否し、明示的な--replace-sidだけが元レコードを退避して5列形式へ移行できる。
sid_legacy_before=$'sid-A\t'"$sid_good_dir"
printf '%s\n' "$sid_legacy_before" > "$sid_dir/$sid_name.sid"
if run_sid_new --resume sid-D >"$TEST_TMP/sid-legacy.stdout" 2>"$TEST_TMP/sid-legacy.stderr"; then
  fail "legacy SID record unexpectedly launched without --replace-sid"
fi
assert_eq "$(<"$sid_dir/$sid_name.sid")" "$sid_legacy_before"
grep -Fq 'cannot be safely resolved' "$TEST_TMP/sid-legacy.stderr" || fail "legacy SID refusal lacked the safe-resolution diagnostic"
# conflict名は秒+pidなので、直前のstale置換と別の退避先になるよう1秒だけ離す。
sleep 1
sid_legacy_stderr="$TEST_TMP/sid-legacy-replace.stderr"
run_sid_new --resume sid-D --replace-sid >"$TEST_TMP/sid-legacy-replace.stdout" 2>"$sid_legacy_stderr" \
  || fail "--replace-sid did not migrate a legacy SID record: $(<"$sid_legacy_stderr")"
assert_eq "$(cut -f1 "$sid_dir/$sid_name.sid")" "sid-D"
assert_eq "$(cut -f3 "$sid_dir/$sid_name.sid")" "-"
[ "$(awk -F '\t' 'NR == 1 { print NF }' "$sid_dir/$sid_name.sid")" = "5" ] \
  || fail "legacy SID replacement did not publish a binding-aware record"
sid_legacy_backup=""
for sid_legacy_candidate in "$sid_dir"/$sid_name.sid.conflict-*; do
  [ -f "$sid_legacy_candidate" ] || continue
  if [ "$(<"$sid_legacy_candidate")" = "$sid_legacy_before" ]; then
    sid_legacy_backup="$sid_legacy_candidate"
    break
  fi
done
[ -n "$sid_legacy_backup" ] || fail "legacy SID replacement did not preserve a conflict backup"
assert_eq "$(<"$sid_legacy_backup")" "$sid_legacy_before"
grep -Fq 'LEGACY-SID-REPLACED' "$sid_legacy_stderr" || fail "legacy SID replacement warning missing"
stop_sid_screen
pass "legacy SID needs --replace-sid and then migrates through the conflict backup path"

# 6. A live name lock held by another cooperating invocation makes the second
# invocation time out before screen creation; it is never removed implicitly.
printf 'sid-D\t%s\t-\tlock-launch\n' "$sid_good_dir" > "$sid_dir/$sid_name.sid"
sid_lock_ready="$TEST_TMP/sid-lock-ready"
sid_lock_release="$TEST_TMP/sid-lock-release"
(
  . "$ROOT/bin/wk-common.sh"
  wk_sid_lock_acquire "$sid_dir" "$sid_name" || exit 1
  : > "$sid_lock_ready"
  # 固定sleepだと高負荷時に2本目の到達前に解放され、ロック迂回と誤判定する。合図まで保持する。
  while [ ! -f "$sid_lock_release" ]; do sleep 0.02; done
  wk_sid_lock_release "$WK_SID_LOCK_PATH"
) &
sid_lock_pid=$!
while [ ! -f "$sid_lock_ready" ]; do sleep 0.02; done
if WK_SID_LOCK_TIMEOUT_SEC=0 run_sid_new --resume sid-D >"$TEST_TMP/sid-lock.stdout" 2>"$TEST_TMP/sid-lock.stderr"; then
  : > "$sid_lock_release"
  fail "second same-name invocation bypassed the SID lock"
fi
: > "$sid_lock_release"
grep -Fq "sid update lock failed: lock $sid_dir/.locks/$sid_name.lock is held by pid $$" "$TEST_TMP/sid-lock.stderr" \
  || fail "lock refusal was not diagnostic"
wait "$sid_lock_pid" || fail "SID lock holder failed"
pass "same-name concurrent invocation is excluded by the SID lock"

# A crashed lock owner cannot release its directory.  A later acquisition must
# verify the recorded PID is gone, reclaim that stale lock, and become owner.
sid_stale_lock_name="sid-stale-lock-${token}"
sid_stale_lock_path="$sid_dir/.locks/$sid_stale_lock_name.lock"
(exit 0) &
sid_dead_owner=$!
wait "$sid_dead_owner"
mkdir -p "$sid_stale_lock_path"
printf '%s\t%s\t%s\n' "$sid_dead_owner" "$(date +%s)" "dead-owner-generation" \
  > "$sid_stale_lock_path/owner"
WK_SID_LOCK_TIMEOUT_SEC=0 wk_sid_lock_acquire "$sid_dir" "$sid_stale_lock_name" \
  || fail "dead-owner SID lock was not reclaimed"
assert_eq "$(cut -f1 "$WK_SID_LOCK_PATH/owner")" "$$"
wk_sid_lock_release "$WK_SID_LOCK_PATH" || fail "reclaimed SID lock could not be released"
pass "SID lock acquisition reclaims a lock whose recorded owner is dead"

# If neither probe can inspect the recorded owner, its death is not proven.
# Keep the lock instead of treating an empty/failed probe as a stale owner.
sid_unprobeable_lock_name="sid-unprobeable-lock-${token}"
sid_unprobeable_lock_path="$sid_dir/.locks/$sid_unprobeable_lock_name.lock"
mkdir -p "$sid_unprobeable_lock_path"
sid_unprobeable_owner=$'999999999\t0\tunknown'
printf '%s\n' "$sid_unprobeable_owner" > "$sid_unprobeable_lock_path/owner"
(
  kill() { return 1; }
  ps() { return 1; }
  if WK_SID_LOCK_TIMEOUT_SEC=0 wk_sid_lock_acquire "$sid_dir" "$sid_unprobeable_lock_name"; then
    fail "unprobeable SID lock owner was treated as dead"
  fi
)
[ -d "$sid_unprobeable_lock_path" ] || fail "unprobeable SID lock directory was reclaimed"
assert_eq "$(<"$sid_unprobeable_lock_path/owner")" "$sid_unprobeable_owner"
rm -f "$sid_unprobeable_lock_path/owner"
rmdir "$sid_unprobeable_lock_path"
pass "SID lock acquisition keeps a lock whose owner cannot be probed"

# A live holder is reported as contention (with its pid) and a retry hint.
sid_held_lock_name="sid-held-lock-${token}"
sid_held_lock_path="$sid_dir/.locks/$sid_held_lock_name.lock"
mkdir -p "$sid_held_lock_path"
printf '%s\t%s\t%s\n' "$$" "$(date +%s)" "unknown" > "$sid_held_lock_path/owner"
if WK_SID_LOCK_TIMEOUT_SEC=0 wk_sid_lock_acquire "$sid_dir" "$sid_held_lock_name"; then
  fail "SID lock held by a live owner was acquired"
fi
case "$WK_SID_LOCK_ERROR" in
  *"held by pid $$"*"; retry") ;;
  *) fail "busy SID lock error lacks holder/retry: $WK_SID_LOCK_ERROR";;
esac
rm -f "$sid_held_lock_path/owner"
rmdir "$sid_held_lock_path"
pass "SID lock contention names the holder pid and suggests retry"

# The contention diagnostic must not open a FIFO owner entry (it would block).
sid_fifo_lock_name="sid-fifo-lock-${token}"
sid_fifo_lock_path="$sid_dir/.locks/$sid_fifo_lock_name.lock"
mkdir -p "$sid_fifo_lock_path"
mkfifo "$sid_fifo_lock_path/owner"
sid_fifo_out="$TEST_TMP/sid-fifo-lock.out"
(
  if WK_SID_LOCK_TIMEOUT_SEC=0 wk_sid_lock_acquire "$sid_dir" "$sid_fifo_lock_name"; then
    printf 'acquired\n' > "$sid_fifo_out"
  else
    printf '%s\n' "$WK_SID_LOCK_ERROR" > "$sid_fifo_out"
  fi
) &
sid_fifo_pid=$!
sid_fifo_deadline=$((SECONDS + 5))
while kill -0 "$sid_fifo_pid" 2>/dev/null && [ "$SECONDS" -lt "$sid_fifo_deadline" ]; do sleep 0.05; done
if kill -0 "$sid_fifo_pid" 2>/dev/null; then
  kill "$sid_fifo_pid" 2>/dev/null
  # Unblock any reader so the killed job can exit, then clean up.
  : > "$sid_fifo_lock_path/owner" &
  rm -f "$sid_fifo_lock_path/owner"; rmdir "$sid_fifo_lock_path"
  fail "SID lock contention diagnostic blocked on a FIFO owner entry"
fi
wait "$sid_fifo_pid" 2>/dev/null || true
rm -f "$sid_fifo_lock_path/owner"
rmdir "$sid_fifo_lock_path"
case "$(<"$sid_fifo_out")" in
  *"held by pid unknown"*) ;;
  *) fail "FIFO owner entry was not reported as an unknown holder: $(<"$sid_fifo_out")";;
esac
pass "SID lock contention diagnostic does not open a FIFO owner entry"

# A ledger the caller cannot write (e.g. an agent sandbox, 2026-11-24) must
# fail at once with the filesystem reason instead of waiting out the timeout
# and reporting "busy".
# (a) The sandbox case: .locks exists, but creating the lock entry is denied.
# chmod cannot reproduce it (the owner may chmod 700 again), so deny only the
# lock-entry mkdir, as a sandbox profile does.
# The ledger path deliberately contains "File exists": classification must use
# the error reason, not the whole stderr line that also carries the path.
sid_ro_dir="$sid_dir/File exists-readonly-ledger-${token}"
mkdir -p "$sid_ro_dir/.locks"
sid_ro_result=$(
  mkdir() {
    case "${!#}" in
      (*.lock) printf 'mkdir: %s: Operation not permitted\n' "${!#}" >&2; return 1;;
    esac
    command mkdir "$@"
  }
  sid_ro_start=$SECONDS
  if WK_SID_LOCK_TIMEOUT_SEC=5 wk_sid_base_lock_acquire "$sid_ro_dir" "sid-ro-${token}"; then
    printf 'acquired'
    exit 0
  fi
  printf '%s\t%s' "$((SECONDS - sid_ro_start))" "$WK_SID_LOCK_ERROR"
)
case "$sid_ro_result" in
  acquired) fail "SID base lock was acquired although lock creation was denied";;
esac
sid_ro_elapsed="${sid_ro_result%%$'\t'*}"
sid_ro_error="${sid_ro_result#*$'\t'}"
[ "$sid_ro_elapsed" -lt 3 ] || fail "denied SID lock waited ${sid_ro_elapsed}s instead of failing at once"
case "$sid_ro_error" in
  *"Operation not permitted"*sandbox*) ;;
  *) fail "denied SID lock error lacks reason/sandbox hint: $sid_ro_error";;
esac
# (b) A ledger whose .locks directory cannot even be created.
rmdir "$sid_ro_dir/.locks"
chmod 500 "$sid_ro_dir"
if WK_SID_LOCK_TIMEOUT_SEC=5 wk_sid_lock_acquire "$sid_ro_dir" "sid-ro-${token}"; then
  chmod 700 "$sid_ro_dir"
  fail "SID lock was acquired in an unwritable ledger"
fi
chmod 700 "$sid_ro_dir"
rmdir "$sid_ro_dir"
case "$WK_SID_LOCK_ERROR" in
  "cannot create lock directory $sid_ro_dir/.locks: Permission denied"*sandbox*) ;;
  *) fail "unwritable SID ledger error lacks reason/sandbox hint: $WK_SID_LOCK_ERROR";;
esac
pass "SID lock reports an unwritable ledger immediately with a sandbox hint"

# Operators can inspect both the name and SID-derived locks without mutation,
# then explicitly remove known-stale locks (including an empty reclaim marker).
sid_unlock_name="sid-unlock-${token}-1"
printf 'sid-unlock\t%s\t-\tunlock-launch\n' "$sid_good_dir" > "$sid_dir/$sid_unlock_name.sid"
sid_unlock_name_lock="$sid_dir/.locks/$sid_unlock_name.lock"
sid_unlock_digest=$(printf '%s' 'sid-unlock' | /usr/bin/shasum -a 256 | awk 'NR == 1 { print $1 }')
sid_unlock_identity_lock="$sid_dir/.locks/__sid_${sid_unlock_digest}.lock"
(exit 0) &
sid_unlock_dead_owner=$!
wait "$sid_unlock_dead_owner"
for sid_unlock_lock in "$sid_unlock_name_lock" "$sid_unlock_identity_lock"; do
  mkdir -p "$sid_unlock_lock/.reclaim"
  printf '%s\t%s\t%s\n' "$sid_unlock_dead_owner" "$(date +%s)" "dead-owner-generation" > "$sid_unlock_lock/owner"
done
sid_unlock_dry_output=$(HOME="$sid_home" WK_SCREEN="$SCREEN" "$ROOT/bin/wk" unlock "$sid_unlock_name")
grep -Fq "LOCK $sid_unlock_name_lock" <<< "$sid_unlock_dry_output" || fail "unlock dry-run omitted the name lock"
grep -Fq "LOCK $sid_unlock_identity_lock" <<< "$sid_unlock_dry_output" || fail "unlock dry-run omitted the SID-derived lock"
grep -Fq 'PID' <<< "$sid_unlock_dry_output" || fail "unlock dry-run omitted owner probe details"
grep -Fq 'DRY-RUN' <<< "$sid_unlock_dry_output" || fail "unlock without --force was not a dry-run"
[ -d "$sid_unlock_name_lock" ] && [ -d "$sid_unlock_identity_lock" ] || fail "unlock dry-run removed a lock"
sid_unlock_force_output=$(HOME="$sid_home" WK_SCREEN="$SCREEN" "$ROOT/bin/wk" unlock "$sid_unlock_name" --force)
grep -Fq 'UNLOCKED' <<< "$sid_unlock_force_output" || fail "unlock --force did not report release"
[ ! -e "$sid_unlock_name_lock" ] && [ ! -e "$sid_unlock_identity_lock" ] || fail "unlock --force left a stale lock"
pass "wk unlock displays locks, stays dry without --force, and force-releases stale locks"

# A lock can become live after its displayed/preflight state.  The final check
# immediately before removal must catch that change and leave it untouched.
sid_unlock_recheck_name="sid-unlock-recheck-${token}-1"
sid_unlock_recheck_lock="$sid_dir/.locks/$sid_unlock_recheck_name.lock"
mkdir -p "$sid_unlock_recheck_lock/.reclaim"
printf '%s\t%s\t%s\n' "$sid_unlock_dead_owner" "$(date +%s)" "dead-owner-generation" \
  > "$sid_unlock_recheck_lock/owner"
wk_sid_lock_owner_is_stale "$sid_unlock_recheck_lock" \
  || fail "unlock recheck fixture was not initially stale"
printf '%s\t%s\tunknown\n' "$$" "$(date +%s)" > "$sid_unlock_recheck_lock/owner"
if wk_sid_lock_force_release "$sid_unlock_recheck_lock"; then
  fail "unlock force-release removed a lock that became live before deletion"
fi
[ -f "$sid_unlock_recheck_lock/owner" ] || fail "final owner recheck removed a now-live owner"
[ -d "$sid_unlock_recheck_lock" ] || fail "final owner recheck removed a now-live lock"
rm -f "$sid_unlock_recheck_lock/owner"
rmdir "$sid_unlock_recheck_lock/.reclaim" "$sid_unlock_recheck_lock"
pass "wk unlock rechecks immediately before deletion and preserves a newly live lock"

# The pair is released sequentially.  If the second removal fails, report the
# name lock as released and the SID lock as remaining instead of claiming full
# success.  The temporary rm wrapper fails only for the SID lock's owner.
sid_unlock_partial_name="sid-unlock-partial-${token}-1"
printf 'sid-unlock-partial\t%s\t-\tunlock-launch\n' "$sid_good_dir" > "$sid_dir/$sid_unlock_partial_name.sid"
sid_unlock_partial_name_lock="$sid_dir/.locks/$sid_unlock_partial_name.lock"
sid_unlock_partial_digest=$(printf '%s' 'sid-unlock-partial' | /usr/bin/shasum -a 256 | awk 'NR == 1 { print $1 }')
sid_unlock_partial_identity_lock="$sid_dir/.locks/__sid_${sid_unlock_partial_digest}.lock"
for sid_unlock_lock in "$sid_unlock_partial_name_lock" "$sid_unlock_partial_identity_lock"; do
  mkdir -p "$sid_unlock_lock/.reclaim"
  printf '%s\t%s\t%s\n' "$sid_unlock_dead_owner" "$(date +%s)" "dead-owner-generation" > "$sid_unlock_lock/owner"
done
sid_unlock_fake_bin="$TEST_TMP/sid-unlock-fake-bin"
mkdir -p "$sid_unlock_fake_bin"
printf '%s\n' \
  '#!/bin/bash' \
  'if [ "${2:-}" = "${WK_TEST_FAIL_RM_PATH:-}" ]; then exit 1; fi' \
  'exec /bin/rm "$@"' > "$sid_unlock_fake_bin/rm"
chmod 700 "$sid_unlock_fake_bin/rm"
sid_unlock_partial_stdout="$TEST_TMP/sid-unlock-partial.stdout"
sid_unlock_partial_stderr="$TEST_TMP/sid-unlock-partial.stderr"
if HOME="$sid_home" WK_SCREEN="$SCREEN" PATH="$sid_unlock_fake_bin:$PATH" \
  WK_TEST_FAIL_RM_PATH="$sid_unlock_partial_identity_lock/owner" \
  "$ROOT/bin/wk" unlock "$sid_unlock_partial_name" --force \
  >"$sid_unlock_partial_stdout" 2>"$sid_unlock_partial_stderr"; then
  fail "unlock --force reported success after its SID lock removal failed"
fi
grep -Fq "UNLOCKED name-lock: $sid_unlock_partial_name_lock" "$sid_unlock_partial_stdout" \
  || fail "unlock partial failure did not report the released name lock"
grep -Fq 'FAILED sid-lock:' "$sid_unlock_partial_stderr" \
  || fail "unlock partial failure did not report the failed SID lock"
grep -Fq "REMAINING sid-lock: $sid_unlock_partial_identity_lock" "$sid_unlock_partial_stderr" \
  || fail "unlock partial failure did not report the remaining SID lock"
grep -Fq 'Manual confirmation is required.' "$sid_unlock_partial_stderr" \
  || fail "unlock partial failure omitted its manual-confirmation guidance"
[ ! -e "$sid_unlock_partial_name_lock" ] || fail "unlock partial failure left the reported name lock"
[ -f "$sid_unlock_partial_identity_lock/owner" ] || fail "unlock partial failure changed the remaining SID lock"
pass "wk unlock reports released and remaining locks after a partial failure"

# A PID that can be confirmed alive keeps the lock even when the operator
# explicitly chooses --force.
sid_unlock_live_name="sid-unlock-live-${token}-1"
sid_unlock_live_lock="$sid_dir/.locks/$sid_unlock_live_name.lock"
mkdir -p "$sid_unlock_live_lock"
printf '%s\t%s\tunknown\n' "$$" "$(date +%s)" > "$sid_unlock_live_lock/owner"
sid_unlock_live_stderr="$TEST_TMP/sid-unlock-live.stderr"
if HOME="$sid_home" WK_SCREEN="$SCREEN" "$ROOT/bin/wk" unlock "$sid_unlock_live_name" --force \
  >"$TEST_TMP/sid-unlock-live.stdout" 2>"$sid_unlock_live_stderr"; then
  fail "unlock --force accepted a live-owner lock"
fi
grep -Fq 'WARNING' "$sid_unlock_live_stderr" || fail "unlock --force omitted its live-owner warning"
grep -Fq 'REFUSED' "$sid_unlock_live_stderr" || fail "unlock --force omitted its live-owner refusal"
[ -d "$sid_unlock_live_lock" ] || fail "unlock --force removed a live-owner lock"
pass "wk unlock refuses to force-release a lock with a live owner"

# Preflight all selected locks before changing either one.  In particular, an
# owner entry with an unexpected type must not leave the lock pair split.
sid_unlock_unsafe_name="sid-unlock-unsafe-${token}-1"
printf 'sid-unlock-unsafe\t%s\t-\tunlock-launch\n' "$sid_good_dir" > "$sid_dir/$sid_unlock_unsafe_name.sid"
sid_unlock_unsafe_name_lock="$sid_dir/.locks/$sid_unlock_unsafe_name.lock"
sid_unlock_unsafe_digest=$(printf '%s' 'sid-unlock-unsafe' | /usr/bin/shasum -a 256 | awk 'NR == 1 { print $1 }')
sid_unlock_unsafe_identity_lock="$sid_dir/.locks/__sid_${sid_unlock_unsafe_digest}.lock"
mkdir -p "$sid_unlock_unsafe_name_lock" "$sid_unlock_unsafe_identity_lock/owner"
printf '%s\t%s\t%s\n' "$sid_unlock_dead_owner" "$(date +%s)" "dead-owner-generation" \
  > "$sid_unlock_unsafe_name_lock/owner"
sid_unlock_unsafe_stderr="$TEST_TMP/sid-unlock-unsafe.stderr"
if HOME="$sid_home" WK_SCREEN="$SCREEN" "$ROOT/bin/wk" unlock "$sid_unlock_unsafe_name" --force \
  >"$TEST_TMP/sid-unlock-unsafe.stdout" 2>"$sid_unlock_unsafe_stderr"; then
  fail "unlock --force accepted a non-regular owner entry"
fi
grep -Fq 'REFUSED' "$sid_unlock_unsafe_stderr" || fail "unlock --force omitted its unsafe-owner refusal"
[ -f "$sid_unlock_unsafe_name_lock/owner" ] || fail "unlock --force partially removed the valid name lock"
[ -d "$sid_unlock_unsafe_identity_lock/owner" ] || fail "unlock --force changed the unsafe SID lock"
pass "wk unlock preflight keeps both locks when an owner entry is unsafe"

# Different names resuming one SID must contend on the SID-derived lock.  Hold
# it until both screens exist so the old name-only locking would let both write.
sid_race_a="sid-race-a-${token}-1"
sid_race_b="sid-race-b-${token}-1"
sid_race_ready="$TEST_TMP/sid-race-ready"
sid_race_release="$TEST_TMP/sid-race-release"
TEST_SESSIONS+=("${PFX}${sid_race_a}" "${PFX}${sid_race_b}")
(
  wk_sid_identity_lock_acquire "$sid_dir" "sid-A" || exit 1
  held_identity_lock="$WK_SID_IDENTITY_LOCK_PATH"
  : > "$sid_race_ready"
  while [ ! -f "$sid_race_release" ]; do sleep 0.02; done
  wk_sid_lock_release "$held_identity_lock"
) &
sid_race_holder=$!
while [ ! -f "$sid_race_ready" ]; do sleep 0.02; done
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=10 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 WK_SID_LOCK_TIMEOUT_SEC=8 \
  "$ROOT/bin/wk" new "$sid_race_a" --resume sid-A "$sid_good_dir" \
  >"$TEST_TMP/sid-race-a.stdout" 2>"$TEST_TMP/sid-race-a.stderr" &
sid_race_pid_a=$!
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=10 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 WK_SID_LOCK_TIMEOUT_SEC=8 \
  "$ROOT/bin/wk" new "$sid_race_b" --resume sid-A "$sid_good_dir" \
  >"$TEST_TMP/sid-race-b.stdout" 2>"$TEST_TMP/sid-race-b.stderr" &
sid_race_pid_b=$!
wait_for_sid_screen_name "${PFX}${sid_race_a}" || fail "first SID race screen did not appear"
wait_for_sid_screen_name "${PFX}${sid_race_b}" || fail "second SID race screen did not appear"
: > "$sid_race_release"
wait "$sid_race_holder" || fail "SID race lock holder failed"
if wait "$sid_race_pid_a"; then sid_race_rc_a=0; else sid_race_rc_a=$?; fi
if wait "$sid_race_pid_b"; then sid_race_rc_b=0; else sid_race_rc_b=$?; fi
case "$sid_race_rc_a:$sid_race_rc_b" in 0:2|2:0) ;; *) fail "same-SID race returned $sid_race_rc_a/$sid_race_rc_b instead of one success and one refusal: a=[$(cat "$TEST_TMP/sid-race-a.stderr")] b=[$(cat "$TEST_TMP/sid-race-b.stderr")]";; esac
sid_race_records=0
[ -f "$sid_dir/$sid_race_a.sid" ] && sid_race_records=$((sid_race_records + 1))
[ -f "$sid_dir/$sid_race_b.sid" ] && sid_race_records=$((sid_race_records + 1))
assert_eq "$sid_race_records" "1"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_race_a}" -X quit >/dev/null 2>&1 || true
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_race_b}" -X quit >/dev/null 2>&1 || true
pass "different names cannot concurrently publish the same SID"

# Interrupt kill recovery while it waits for the same SID lock.  Its name lock
# and snapshot must be removed by the signal trap.
kill_signal_name="kill-signal-${token}-1"
kill_signal_id="33333333-3333-4333-8333-333333333333"
kill_signal_jsonl="$kill_sid_pdir/$kill_signal_id.jsonl"
kill_signal_ready="$TEST_TMP/kill-signal-ready"
kill_signal_release="$TEST_TMP/kill-signal-release"
printf '{"type":"user"}\n' > "$kill_signal_jsonl"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -U -dmS "${PFX}${kill_signal_name}" bash -lc "cd '$sid_good_dir' && WK_TEST_SESSION_JSONL='$kill_signal_jsonl' exec '$ROOT/tests/fixtures/fake-claude.sh' --name '$kill_signal_name'"
TEST_SESSIONS+=("${PFX}${kill_signal_name}")
wait_for_sid_screen_name "${PFX}${kill_signal_name}" || fail "kill signal screen did not appear"
(
  wk_sid_identity_lock_acquire "$sid_dir" "$kill_signal_id" || exit 1
  held_identity_lock="$WK_SID_IDENTITY_LOCK_PATH"
  : > "$kill_signal_ready"
  while [ ! -f "$kill_signal_release" ]; do sleep 0.02; done
  wk_sid_lock_release "$held_identity_lock"
) &
kill_signal_holder=$!
while [ ! -f "$kill_signal_ready" ]; do sleep 0.02; done
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_SID_LOCK_TIMEOUT_SEC=8 \
  "$ROOT/bin/wk" kill --hard "$kill_signal_name" >"$TEST_TMP/kill-signal.stdout" 2>"$TEST_TMP/kill-signal.stderr" &
kill_signal_pid=$!
for _ in $(seq 1 100); do
  compgen -G "$sid_dir/.${kill_signal_name}.sid.recovery.*" >/dev/null \
    && [ -d "$sid_dir/.locks/$kill_signal_name.lock" ] && break
  sleep 0.02
done
compgen -G "$sid_dir/.${kill_signal_name}.sid.recovery.*" >/dev/null || fail "kill recovery snapshot was not created"
kill -TERM "$kill_signal_pid"
if wait "$kill_signal_pid"; then fail "interrupted kill recovery unexpectedly succeeded"; fi
[ ! -e "$sid_dir/.locks/$kill_signal_name.lock" ] || fail "kill recovery left its name lock after TERM"
if compgen -G "$sid_dir/.${kill_signal_name}.sid.recovery.*" >/dev/null; then
  fail "kill recovery left its snapshot after TERM"
fi
: > "$kill_signal_release"
wait "$kill_signal_holder" || fail "kill signal identity-lock holder failed"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${kill_signal_name}" -X quit >/dev/null 2>&1 || true
pass "kill recovery releases its lock and snapshot on TERM"

# [f] If the final atomic pointer publication fails after an immutable
# generation exists, the previous pointer remains byte-identical.
rollback_dir="$TEST_TMP/sid-rollback"
rollback_name="rollback-${token}"
mkdir -p "$rollback_dir"
wk_sid_publish_atomic "$rollback_dir" "$rollback_name" "sid-old" "$sid_good_dir" "-" "old-launch" \
  || fail "could not seed rollback pointer"
rollback_before="$(<"$rollback_dir/$rollback_name.sid")"
wk_sid_generation_create "$rollback_dir" "$rollback_name" "new-generation" "sid-new" "$sid_good_dir" "-" "new-launch" \
  || fail "could not create rollback generation"
chmod 500 "$rollback_dir"
if wk_sid_publish_atomic "$rollback_dir" "$rollback_name" "sid-new" "$sid_good_dir" "-" "new-launch" 2>/dev/null; then
  chmod 700 "$rollback_dir"
  fail "pointer publication unexpectedly succeeded in a non-writable registry"
fi
chmod 700 "$rollback_dir"
assert_eq "$(<"$rollback_dir/$rollback_name.sid")" "$rollback_before"
assert_eq "$(cut -f1 "$rollback_dir/generations/$rollback_name.new-generation.sid")" "sid-new"
pass "[f] failed pointer publication rolls back to the unchanged prior pointer"

# 7. Readers see either complete old or complete new records during repeated
# temp-file + rename publication, never an empty/truncated record.
atomic_dir="$TEST_TMP/atomic-sid"
atomic_name="atomic-${token}"
mkdir -p "$atomic_dir"
wk_sid_publish_atomic "$atomic_dir" "$atomic_name" "seed" "$good_dir" "-" "0" \
  || fail "could not seed atomic SID record"
(
  for n in $(seq 1 120); do
    wk_sid_publish_atomic "$atomic_dir" "$atomic_name" "sid-$n" "$good_dir" "-" "$n" || exit 1
  done
) &
atomic_writer=$!
while kill -0 "$atomic_writer" 2>/dev/null; do
  [ -s "$atomic_dir/$atomic_name.sid" ] || fail "reader observed an empty SID record"
  awk -F '\t' 'NR != 1 || NF != 4 { exit 1 } END { exit(NR == 1 ? 0 : 1) }' "$atomic_dir/$atomic_name.sid" \
    || fail "reader observed a truncated SID record"
done
wait "$atomic_writer" || fail "atomic SID writer failed"
pass "atomic SID publication never exposes an empty or truncated record"

# 8. A different name already bound to the same SID is refused (cross-name
#    duplicate binding, e.g. rename via --resume leaving the old name's
#    record in place) unless --replace-sid is given.
sid_alias_owner="sid-alias-owner-${token}"
printf 'sid-A\t%s\t-\towner-launch\n' "$sid_good_dir" > "$sid_dir/$sid_alias_owner.sid"
sid_alias_name="sid-a-${token}-1"
TEST_SESSIONS+=("${PFX}${sid_alias_name}")
sid_alias_stderr="$TEST_TMP/sid-alias.stderr"
if HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_alias_name" --resume sid-A "$sid_good_dir" \
  >"$TEST_TMP/sid-alias.stdout" 2>"$sid_alias_stderr"; then
  fail "cross-name SID alias unexpectedly succeeded without --replace-sid"
fi
grep -Fq 'REFUSED' "$sid_alias_stderr" || fail "cross-name SID alias refusal lacked a diagnostic"
grep -Fq "$sid_alias_owner" "$sid_alias_stderr" || fail "cross-name SID alias refusal omitted the owning name"
[ ! -e "$sid_dir/$sid_alias_name.sid" ] || fail "cross-name SID alias refusal still wrote a record"
if SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -ls 2>/dev/null | grep -q "\.${PFX}${sid_alias_name}[[:space:]]"; then
  fail "cross-name SID alias refusal left a screen running"
fi
pass "a SID already bound to another name is refused without --replace-sid"

# 9. --replace-sid allows the intentional shared/renamed binding and records
#    a NOTE (not a hard failure) pointing at the other name.
sid_alias_stderr2="$TEST_TMP/sid-alias2.stderr"
HOME="$sid_home" SCREENDIR="$SID_SCREEN_DIR" WK_SCREEN="$SCREEN" \
  WK_CLAUDE_BIN="$ROOT/tests/fixtures/fake-claude.sh" WK_STATE_HOOKS=0 \
  WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk" new "$sid_alias_name" --resume sid-A --replace-sid "$sid_good_dir" \
  >"$TEST_TMP/sid-alias2.stdout" 2>"$sid_alias_stderr2" \
  || fail "cross-name SID alias with --replace-sid failed: $(<"$sid_alias_stderr2")"
assert_eq "$(cut -f1 "$sid_dir/$sid_alias_name.sid")" "sid-A"
grep -Fq 'NOTE' "$sid_alias_stderr2" || fail "--replace-sid cross-name binding lacked a NOTE diagnostic"
grep -Fq "$sid_alias_owner" "$sid_alias_stderr2" || fail "--replace-sid cross-name NOTE omitted the other name"
SCREENDIR="$SID_SCREEN_DIR" "$SCREEN" -S "${PFX}${sid_alias_name}" -X quit >/dev/null 2>&1 || true
sleep 0.1
pass "--replace-sid allows an intentional cross-name SID binding with a NOTE"

# Direct screen launch failure must not be turned into a later false success.
sid_screen_fail_name="sid-screen-fail-${token}-1"
screen_launch_fail="$TEST_TMP/screen-launch-fail"
cat >"$screen_launch_fail" <<'EOF'
#!/bin/sh
if [ "$1" = -ls ]; then echo 'No Sockets found.'; exit 1; fi
exit 1
EOF
chmod +x "$screen_launch_fail"
if HOME="$sid_home" WK_SCREEN="$screen_launch_fail" WK_STATE_HOOKS=0 \
  "$ROOT/bin/wk" new "$sid_screen_fail_name" "$good_dir" >"$TEST_TMP/screen-fail.stdout" 2>"$TEST_TMP/screen-fail.stderr"; then
  fail "screen launch failure was reported as success"
fi
grep -Fq 'screen launch failed' "$TEST_TMP/screen-fail.stderr" || fail "screen launch failure diagnostic missing"
pass "screen -dmS failure stops before success reporting"

# wk-req must preserve the explicit replacement confirmation in its request.
replace_req_base="replace-req-${token}"
replace_req_name="${replace_req_base}-1"
replace_req_spawn="$TEST_TMP/replace-req-spawn"
mkdir -p "$replace_req_spawn/requests" "$replace_req_spawn/results"
TEST_SESSIONS+=("${PFX}${replace_req_name}")
start_fake_req_spawner "$replace_req_spawn/requests" "$replace_req_spawn/results" "$replace_req_name" "$replace_req_base" "$good_dir" "$TEST_TMP/replace-req-claude" "$TEST_TMP/replace-req-marker" "--base-name $replace_req_base --replace-sid"
if ! WK_SPAWN_BASE="$replace_req_spawn" WK_SCREEN="$SCREEN" WK_CLAUDE_BIN="$TEST_TMP/replace-req-claude" \
  WK_REQUEST_TIMEOUT_SEC=5 WK_REQUEST_POLL_INTERVAL_SEC=0.05 WK_LAUNCH_TIMEOUT_SEC=4 WK_LAUNCH_POLL_INTERVAL_SEC=0.05 \
  "$ROOT/bin/wk-req" "$replace_req_base" --replace-sid "$good_dir" >"$TEST_TMP/replace-req.stdout" 2>"$TEST_TMP/replace-req.stderr"; then
  fail "wk-req --replace-sid failed: $(<"$TEST_TMP/replace-req.stderr")"
fi
wait "$TEST_SPAWNER_PID" || fail "fake replacement request spawner failed"
TEST_SPAWNER_PID=""
pass "wk-req transparently forwards --replace-sid"

# wk_python3(): PATH上にtomllib搭載/非搭載のダミーpython3実行系を並べ、バージョン
# 番号ではなく実際の `import tomllib` 成功で選ぶことを確認する。サブシェルで囲み、
# PATH差し替えとキャッシュ変数の汚染を外側のテストに波及させない。
(
  fakepy_dir="$TEST_TMP/fakepy"
  mkdir -p "$fakepy_dir"

  cat > "$fakepy_dir/python3" <<'FAKE'
#!/bin/sh
if [ "$1" = "-c" ] && [ "$2" = "import tomllib" ]; then exit 1; fi
echo "Python 3.9.6 (fake, no tomllib)"
exit 0
FAKE
  chmod +x "$fakepy_dir/python3"

  cat > "$fakepy_dir/python3.11" <<'FAKE'
#!/bin/sh
if [ "$1" = "-c" ] && [ "$2" = "import tomllib" ]; then exit 0; fi
echo "Python 3.11.0 (fake, tomllib)"
exit 0
FAKE
  chmod +x "$fakepy_dir/python3.11"

  unset WK_PYTHON3 WK_PYTHON3_CACHE
  export PATH="$fakepy_dir:/usr/bin:/bin"
  picked="$(wk_python3)"
  [ "$picked" = "$fakepy_dir/python3.11" ] || fail "wk_python3 がtomllib搭載の python3.11 を選ばなかった: $picked"
)
pass "wk_python3 はPATH先頭のtomllib非搭載python3より、実際にtomllibが通るバージョン付きpython3を優先する"

(
  fakepy_dir="$TEST_TMP/fakepy-fallback"
  mkdir -p "$fakepy_dir"

  cat > "$fakepy_dir/python3" <<'FAKE'
#!/bin/sh
if [ "$1" = "-c" ] && [ "$2" = "import tomllib" ]; then exit 1; fi
echo "Python 3.9.6 (fake, no tomllib)"
exit 0
FAKE
  chmod +x "$fakepy_dir/python3"

  unset WK_PYTHON3 WK_PYTHON3_CACHE
  export PATH="$fakepy_dir:/usr/bin:/bin"
  picked="$(wk_python3)"
  [ "$picked" = "$fakepy_dir/python3" ] || fail "tomllib搭載が無い場合に素のpython3へフォールバックしなかった: $picked"
)
pass "wk_python3 はtomllib搭載のpython3が無ければ素のpython3にフォールバックする(エラーにしない)"

(
  unset WK_PYTHON3_CACHE
  export WK_PYTHON3=/custom/python3
  picked="$(wk_python3)"
  [ "$picked" = "/custom/python3" ] || fail "WK_PYTHON3 override が優先されなかった: $picked"
)
pass "wk_python3 は WK_PYTHON3 の明示指定を無条件で優先する"

# wk new --suffix: 引数の検証は起動前に失敗し、セッションを作らない。
suffix_base="suffixarg$$"
for suffix_case in "" "--auto" "日本語" "a b" "x/y"; do
  if "$ROOT/bin/wk" new "$suffix_base" --suffix "$suffix_case" >"$TEST_TMP/suffix.out" 2>"$TEST_TMP/suffix.err"; then
    fail "wk new --suffix '$suffix_case' が成功した"
  fi
done
if "$ROOT/bin/wk" new "$suffix_base" --suffix >"$TEST_TMP/suffix.out" 2>"$TEST_TMP/suffix.err"; then
  fail "wk new --suffix (値なし) が成功した"
fi
if "$ROOT/bin/wk" new "$suffix_base" --exact-name --suffix cc >"$TEST_TMP/suffix.out" 2>"$TEST_TMP/suffix.err"; then
  fail "wk new --exact-name --suffix が成功した"
fi
grep -Fq -- "--exact-name と --suffix は併用できません" "$TEST_TMP/suffix.err" \
  || fail "--exact-name と --suffix の併用エラーメッセージが無い"
"$SCREEN" -ls 2>/dev/null | grep -Fq "${PFX}${suffix_base}" \
  && fail "不正な --suffix でセッションが作られた"
pass "wk new --suffix は不正な値・--exact-name との併用を起動前に拒否する"

printf 'PASS %d tests\n' "$TEST_COUNT"
