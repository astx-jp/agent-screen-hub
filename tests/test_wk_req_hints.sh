#!/bin/bash
# wk-req --prompt-file / hints.conf の回帰テスト(セッションは起動しない)。
set -euo pipefail
while IFS= read -r _v; do unset "$_v"; done < <(compgen -e | grep -E '^(WK_|SC_CONF_FILE$)' || true)
export WK_SCRATCH_CLEANUP=0  # tests never sweep the real temp root (wk_scratch.py cleanup)
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/bin/wk-common.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/wk-req-hints.XXXXXX")
trap 'rm -rf "$TMP"' EXIT INT TERM
fail=0
check() { # $1=label $2=expected $3=actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]" >&2; fail=1; fi
}
cat > "$TMP/hints.conf" <<'CONF'
# コメントと空行は無視する
example\.test|demo

github\.com/example/project|m2
CONF
resolve() { printf '%s' "$1" > "$TMP/p"; wk_resolve_prompt_hint "$TMP/hints.conf" "$TMP/p"; echo "$WK_HINT_NAME $WK_HINT_NOTE"; }

check "Slack URL -> demo" "demo hint=example.test" \
  "$(resolve 'https://example.test/archives/C1/p1 を読んで')"
check "手がかりなし -> ws" "ws hint=none" "$(resolve '手がかりのない依頼')"
check "複数プロジェクト -> ws + 候補" "ws hint=ambiguous candidates=demo,m2" \
  "$(resolve 'example.test と github.com/example/project')"
check "同一プロジェクトへの重複ヒットは1件扱い" "demo hint=example.test" \
  "$(resolve 'example.test example.test')"
check "project-b は候補にならない" "ws hint=none" "$(resolve 'project-b project-a')"
printf '' > "$TMP/p"; wk_resolve_prompt_hint "$TMP/none.conf" "$TMP/p"
check "hints.conf 無し -> ws" "ws hint=none" "$WK_HINT_NAME $WK_HINT_NOTE"

# wk-req 本体: 起動前に落ちる経路(セッションは作られない)
export HOME="$TMP/home" WK_SKIP_CODEX=1 WK_CONF_DIR="$TMP/conf"
mkdir -p "$HOME" "$WK_CONF_DIR"
out=$("$ROOT/bin/wk-req" --prompt-file 2>&1) && rc=0 || rc=$?
check "値なしは FAIL" "1" "$rc"
case "$out" in *"値がありません"*) check "値なしのメッセージ" a a ;; *) check "値なしのメッセージ" a "$out" ;; esac
out=$("$ROOT/bin/wk-req" --prompt-file "$TMP/nonexistent" 2>&1) && rc=0 || rc=$?
check "ファイル無しは FAIL" "1" "$rc"
case "$out" in *"読めません"*) check "ファイル無しのメッセージ" a a ;; *) check "ファイル無しのメッセージ" a "$out" ;; esac
case "$("$ROOT/bin/wk-req" --help)" in *"--prompt-file"*) check "help に記載" a a ;; *) check "help に記載" a missing ;; esac

# 原文保持: 番兵方式で末尾改行・日本語・引用符が欠けない
printf '1行目 "引用" $HOME `x`\n\n末尾改行あり\n' > "$TMP/orig"
t=$(cat "$TMP/orig"; printf x); t=${t%x}
printf '%s' "$t" > "$TMP/copy"
cmp -s "$TMP/orig" "$TMP/copy" && check "原文一致" a a || check "原文一致" a differs

# Codex 経路: bin を複製して wk-codex.py / wk を差し替え、初回指示の送達だけを検証する
FAKE="$TMP/fakebin"; mkdir -p "$FAKE"
cp "$ROOT"/bin/sc-req "$ROOT"/bin/wk-common.sh "$ROOT"/bin/_lib.sh "$FAKE"/ 2>/dev/null || true
printf 'import os, sys\nsys.exit(int(os.environ.get("FAKE_CODEX_RC", "0")))\n' > "$FAKE/wk-codex.py"
printf '#!/bin/bash\nprintf "%%s|" "$@" > "$FAKE_WK_LOG"\necho "SENT x thread=t turn=u"\n' > "$FAKE/sc"
chmod +x "$FAKE"/*
printf 'codex 依頼文\n2行目\n' > "$TMP/cp"
out=$(FAKE_WK_LOG="$TMP/wklog" "$FAKE/sc-req" cx --agent codex --prompt-file "$TMP/cp" 2>&1) && rc=0 || rc=$?
check "Codex 経路: 成功" "0" "$rc"
case "$out" in *"PROMPT cx SENT"*) check "Codex 経路: PROMPT 出力" a a ;; *) check "Codex 経路: PROMPT 出力" a "$out" ;; esac
exp="cmd|cx|"$(cat "$TMP/cp"; printf x); exp="${exp%x}|--wait|0|"
got=$(cat "$TMP/wklog"; printf x); got=${got%x}
check "Codex 経路: wk cmd 引数" "$exp" "$got"
rm -f "$TMP/wklog"
out=$(FAKE_CODEX_RC=1 FAKE_WK_LOG="$TMP/wklog" "$FAKE/sc-req" cx --agent codex --prompt-file "$TMP/cp" 2>&1) && rc=0 || rc=$?
check "Codex 起動失敗は status 継承" "1" "$rc"
[ ! -e "$TMP/wklog" ] && check "起動失敗時は送らない" a a || check "起動失敗時は送らない" a sent
exit "$fail"
