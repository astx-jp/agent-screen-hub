#!/bin/bash
# Test-only Claude stand-in. Keep argv[0] as this path so wk's exact process
# matcher exercises the same contract it uses for WK_CLAUDE_BIN.  Real Claude
# writes transcript records and closes the JSONL between writes; never keep a
# transcript fd open here, or lsof-based attribution bugs become invisible.
name=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --name)
      shift
      name="${1:-}"
      ;;
  esac
  shift
done

if [ -n "${WK_TEST_SESSION_JSONL:-}" ]; then
  if [ -n "${WK_TEST_DECOY_JSONL:-}" ]; then
    mkdir -p "$(dirname "$WK_TEST_DECOY_JSONL")"
    decoy_sid="$(basename "$WK_TEST_DECOY_JSONL" .jsonl)"
    printf '{"type":"custom-title","customTitle":"not-%s","sessionId":"%s"}\n' "$name" "$decoy_sid" >> "$WK_TEST_DECOY_JSONL"
    printf '{"type":"agent-name","agentName":"not-%s","sessionId":"%s"}\n' "$name" "$decoy_sid" >> "$WK_TEST_DECOY_JSONL"
  fi
  mkdir -p "$(dirname "$WK_TEST_SESSION_JSONL")"
  session_sid="$(basename "$WK_TEST_SESSION_JSONL" .jsonl)"
  printf '{"type":"custom-title","customTitle":"%s","sessionId":"%s"}\n' "$name" "$session_sid" >> "$WK_TEST_SESSION_JSONL"
  printf '{"type":"agent-name","agentName":"%s","sessionId":"%s"}\n' "$name" "$session_sid" >> "$WK_TEST_SESSION_JSONL"
fi
# --resume は会話を読み込んでからフォルダ信頼ダイアログを描画する。その遅れを模擬する。
# wk の起動確認は argv[0] がこのパスの子プロセスを探すため、exec -a で bash 自体を
# 置き換えてから遅延・描画する(本体は fake-claude-delayed-dialog.sh)。
if [ -n "${WK_TEST_DELAYED_TRUST_DIALOG_SEC:-}" ]; then
  export WK_TEST_FAKE_ARGV0="$0"
  exec -a "$0" /bin/bash "$(dirname "$0")/fake-claude-delayed-dialog.sh"
fi
exec -a "$0" /bin/sleep 60
