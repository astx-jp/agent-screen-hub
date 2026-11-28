#!/bin/bash
# fake-claude.sh から exec される。遅れてフォルダ信頼ダイアログを描画し、入力(Enter)を
# 1行読めたら WK_TEST_DIALOG_ANSWER_FILE に記録する。
sleep "$WK_TEST_DELAYED_TRUST_DIALOG_SEC"
printf 'Is this a project you created or one you trust?\n\n > 1. Yes, I trust this folder\n   2. No, exit\n\n Enter to confirm - Esc to cancel\n'
IFS= read -r _answer
[ -z "${WK_TEST_DIALOG_ANSWER_FILE:-}" ] || printf 'answered\n' > "$WK_TEST_DIALOG_ANSWER_FILE"
# 入力後も wk の起動確認(argv[0] 一致)に見えるよう argv[0] を保つ。
exec -a "$WK_TEST_FAKE_ARGV0" /bin/sleep 60
