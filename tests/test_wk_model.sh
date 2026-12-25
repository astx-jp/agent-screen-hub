#!/bin/bash
# wk new / wk-req --model と、wk restart でのモデル指定の引き継ぎ(mock のみ。実 screen は使わない)。
set -euo pipefail
# Never source the caller's sc.conf: it can replace the fake screen with the real one.
unset SC_CONF_FILE WK_CONF_DIR

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-$HOME/.cache}/wk-model.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT INT TERM
pass_count=0
fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { pass_count=$((pass_count + 1)); }

HOME_DIR="$TMP/home"
PROJECT="$TMP/project"
mkdir -p "$HOME_DIR" "$PROJECT"
PROJECT="$(cd "$PROJECT" && pwd -P)"
SPAWN="$TMP/spawn"
SID_DIR="$HOME_DIR/.local/share/wk-spawn/sid"
mkdir -p "$SID_DIR"

# 1. モデル名の検証と記録の往復(記録の削除で settings.json の既定へ戻る)。
(
  HOME="$HOME_DIR"
  . "$ROOT/bin/wk-common.sh"
  for ok in opus sonnet haiku claude-opus-5-5 claude-sonnet-5.5 my_model; do
    wk_model_name_valid "$ok" || { echo "rejected valid model: $ok" >&2; exit 1; }
  done
  for bad in '' --auto 'opus 1' 'opus;rm' 'opus[1m]' '*' "o'pus" 'a/b'; do
    if wk_model_name_valid "$bad"; then echo "accepted invalid model: $bad" >&2; exit 1; fi
  done
  wk_model_recorded unit1 >/dev/null && { echo "unrecorded name returned a model" >&2; exit 1; }
  wk_model_record unit1 opus
  [ "$(wk_model_recorded unit1)" = opus ] || { echo "record round trip failed" >&2; exit 1; }
  wk_model_record unit1 sonnet
  [ "$(wk_model_recorded unit1)" = sonnet ] || { echo "record overwrite failed" >&2; exit 1; }
  wk_model_record unit1 ""
  if wk_model_recorded unit1 >/dev/null; then echo "empty model did not clear the record" >&2; exit 1; fi
  # 手で壊された記録は使わない(起動コマンドへ混入させない)。
  mkdir -p "$(dirname "$(wk_model_file unit2)")"
  printf 'opus; rm -rf x\n' > "$(wk_model_file unit2)"
  if wk_model_recorded unit2 >/dev/null; then echo "invalid recorded model was trusted" >&2; exit 1; fi
) || fail "model helpers"
pass

# Fake screen: 起動コマンドを記録するだけ(プロセスは立てないので wk new は起動確認で FAIL する)。
FAKE_SCREEN="$TMP/fake-screen"
cat > "$FAKE_SCREEN" <<'SH'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-ls" ]; then
  if [ "$(<"$FAKE_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\n\t123.wk-%s\t(Detached)\n1 Socket in /run.\n' "$FAKE_SCREEN_NAME"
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

# Fake claude: 記録された起動コマンドを再生した時の --model の値を書き出す。
FAKE_CLAUDE="$TMP/fake-claude"
cat > "$FAKE_CLAUDE" <<'SH'
#!/bin/bash
model="(none)"
while [ "$#" -gt 0 ]; do
  [ "$1" = "--model" ] && model="$2"
  shift
done
printf 'MODEL=%s\n' "$model" > "$FAKE_DUMP"
SH
chmod +x "$FAKE_CLAUDE"

name="mdltest1"
printf '0\n' > "$TMP/alive"
run_wk() {
  HOME="$HOME_DIR" WK_SPAWN_BASE="$SPAWN" WK_STATE_DIR="$SPAWN/status" WK_CLAUDE_TMP_ROOT="$TMP/ct" \
    WK_CODEX_STATE_DIR="$SPAWN/codex" WK_LINEAGE_FILE="$TMP/lineage.json" \
    WK_PROJECTS_CONF="$TMP/none.conf" WK_SCREEN="$FAKE_SCREEN" WK_CLAUDE_BIN="$FAKE_CLAUDE" \
    WK_STATE_HOOKS=0 WK_LAUNCH_TIMEOUT_SEC=1 WK_LAUNCH_POLL_INTERVAL_SEC=0.1 WK_SKIP_CODEX=1 \
    WK_SCRATCH_CLEANUP=0 FAKE_ALIVE="$TMP/alive" FAKE_SCREEN_NAME="$name" FAKE_LAUNCH="$TMP/launch" \
    "$@"
}

# 2. wk new --model opus は claude へ --model opus を渡す。起動確認に失敗した起動は記録しない。
rm -f "$TMP/launch"
run_wk "$ROOT/bin/wk" new "$name" --model opus "$PROJECT" > "$TMP/new.out" 2> "$TMP/new.err" || true
[ -s "$TMP/launch" ] || fail "wk new --model did not reach the screen launch: $(cat "$TMP/new.err")"
FAKE_DUMP="$TMP/dump" bash -c "$(<"$TMP/launch")" || fail "recorded launch command did not run"
grep -Fqx 'MODEL=opus' "$TMP/dump" || fail "launch did not pass --model opus: $(cat "$TMP/dump")"
[ ! -e "$HOME_DIR/.local/share/wk-spawn/model/$name.model" ] || fail "failed launch recorded a model"
pass

# 3. --model 無しの起動は --model を付けない(settings.json の既定に従う)。
# 前の偽起動は未確認記録を残すため、独立した名前で試す。
name="mdltest2"
rm -f "$TMP/launch" "$TMP/dump"
run_wk "$ROOT/bin/wk" new "$name" "$PROJECT" > "$TMP/new.out" 2> "$TMP/new.err" || true
[ -s "$TMP/launch" ] || fail "wk new did not reach the screen launch: $(cat "$TMP/new.err")"
FAKE_DUMP="$TMP/dump" bash -c "$(<"$TMP/launch")" || fail "recorded launch command did not run"
grep -Fqx 'MODEL=(none)' "$TMP/dump" || fail "launch without --model passed a model: $(cat "$TMP/dump")"
pass

# 4. 不正な値は起動前に拒否する(wk new / wk-req とも)。
rm -f "$TMP/launch"
if run_wk "$ROOT/bin/wk" new "$name" --model 'opus;id' "$PROJECT" > "$TMP/bad.out" 2> "$TMP/bad.err"; then
  fail "wk new accepted an invalid model"
fi
[ ! -e "$TMP/launch" ] || fail "wk new launched with an invalid model"
grep -Fq -- '--model の値' "$TMP/bad.err" || fail "wk new invalid model message: $(cat "$TMP/bad.err")"
if run_wk "$ROOT/bin/wk" new "$name" --model > "$TMP/bad.out" 2> "$TMP/bad.err"; then
  fail "wk new accepted --model without a value"
fi
if run_wk "$ROOT/bin/wk-req" "$name" --model 'opus 1' "$PROJECT" > "$TMP/req.out" 2> "$TMP/req.err"; then
  fail "wk-req accepted an invalid model"
fi
grep -Fq -- '--model の値' "$TMP/req.err" || fail "wk-req invalid model message: $(cat "$TMP/req.err")"
[ ! -d "$SPAWN/requests" ] || [ -z "$(ls -A "$SPAWN/requests")" ] || fail "wk-req queued a request with an invalid model"
if run_wk "$ROOT/bin/wk-req" "$name" --model > "$TMP/req.out" 2> "$TMP/req.err"; then
  fail "wk-req accepted --model without a value"
fi
run_wk "$ROOT/bin/wk-req" --help | grep -Fq -- '--model <name>' || fail "wk-req --help lacks --model"
pass

# 5. wk restart は記録済みモデルを wk-req へ引き継ぎ、記録が無ければ --model を付けない。
FAKE_REQ_DIR="$TMP/fake-bin"
mkdir -p "$FAKE_REQ_DIR"
cat > "$FAKE_REQ_DIR/sc-req" <<'SH'
#!/bin/bash
set -euo pipefail
[ "${WK_LIFECYCLE_LOCK_HELD:-}" = 1 ]
printf '%s\n' "$*" > "$WK_REQ_ARGS"
SH
chmod +x "$FAKE_REQ_DIR/sc-req"
rname="mdlrestart1"
sid="22222222-2222-4222-8222-222222222222"
(
  HOME="$HOME_DIR"
  . "$ROOT/bin/wk-common.sh"
  enc=$(wk_encode_project_key "$PROJECT")
  mkdir -p "$HOME_DIR/.claude/projects/$enc"
  printf '{"type":"agent-name","agentName":"%s"}\n' "$rname" > "$HOME_DIR/.claude/projects/$enc/$sid.jsonl"
  wk_model_record "$rname" opus
)
printf '%s\t%s\t-\tlaunch\n' "$sid" "$PROJECT" > "$SID_DIR/$rname.sid"
restart() {
  HOME="$HOME_DIR" WK_PROJECTS_CONF="$TMP/none.conf" WK_SCREEN="$FAKE_SCREEN" FAKE_ALIVE="$TMP/alive" \
    FAKE_SCREEN_NAME="$rname" WK_REQ_ARGS="$TMP/restart-args" PATH="$FAKE_REQ_DIR:$PATH" \
    "$ROOT/bin/wk" restart "$rname" > "$TMP/restart.out" 2> "$TMP/restart.err" \
    || fail "restart failed: $(cat "$TMP/restart.out" "$TMP/restart.err")"
}
restart
grep -Fqx -- "$rname --exact-name --resume $sid --agent claude --model opus $PROJECT" "$TMP/restart-args" \
  || fail "restart did not forward the recorded model: $(cat "$TMP/restart-args")"
grep -Fq 'model=opus' "$TMP/restart.out" || fail "restart did not report the forwarded model"
rm -f "$HOME_DIR/.local/share/wk-spawn/model/$rname.model"
restart
grep -Fqx -- "$rname --exact-name --resume $sid --agent claude $PROJECT" "$TMP/restart-args" \
  || fail "restart without a record passed a model: $(cat "$TMP/restart-args")"
pass

printf 'PASS %s tests\n' "$pass_count"
