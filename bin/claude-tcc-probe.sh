#!/bin/bash
# claude-tcc-probe — 固定パスの claude に macOS の許可（フルディスクアクセス）が効いているかを確かめる。
#
# 一時的な LaunchAgent で固定パスの claude を起動し、保護されたフォルダ
# （~/Library/Application Support/Google/Chrome）の項目数を読ませる。launchd から起動すると、
# 許可の対象が呼び出し元のシェルではなく claude 自身になる。モデルを 1 回呼ぶ（haiku）。
# 結果は 1 行で $STATE_DIR/claude-tcc-probe.log に追記し、失敗なら macOS の通知を出す。
#
# Usage: claude-tcc-probe.sh        （claude-stable-sync.sh が版の差し替え後に自動で呼ぶ）
set -u

STATE_DIR="${CLAUDE_STATE_DIR:-$HOME/.local/share/claude-remote-control}"
LOG="$STATE_DIR/claude-tcc-probe.log"
CLAUDE="${CLAUDE_STABLE_DIR:-$HOME/.local/lib/claude-stable}/claude"
TARGET="${CLAUDE_PROBE_DIR:-$HOME/Library/Application Support/Google/Chrome}"
TIMEOUT="${CLAUDE_PROBE_TIMEOUT:-150}"
mkdir -p "$STATE_DIR/probe" || exit 1

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }
ver="$("$CLAUDE" --version 2>/dev/null | head -1)"

if [ ! -d "$TARGET" ]; then log "SKIP 読む対象が無い ($TARGET) claude=$ver"; exit 0; fi

LABEL="com.local.claude-tcc-probe.$$"
PLIST="$STATE_DIR/probe/$LABEL.plist"
OUT="$STATE_DIR/probe/$LABEL.out"
ERR="$STATE_DIR/probe/$LABEL.err"
UID_="$(id -u)"
cleanup() { launchctl bootout "gui/$UID_/$LABEL" >/dev/null 2>&1; rm -f "$PLIST" "$OUT" "$ERR"; }
trap cleanup EXIT

PROMPT="Use the Bash tool to run exactly: ls \"$TARGET\" | wc -l ; then reply with only the number, or the error text if the command failed."
python3 -I - "$PLIST" "$LABEL" "$CLAUDE" "$PROMPT" "$OUT" "$ERR" "$STATE_DIR/probe" "$HOME" <<'PY'
import plistlib, sys
path, label, claude, prompt, out, err, wd, home = sys.argv[1:]
d = {"Label": label,
     "ProgramArguments": [claude, "-p", prompt, "--allowedTools", "Bash", "--model", "claude-haiku-5-5"],
     "WorkingDirectory": wd,
     "EnvironmentVariables": {"HOME": home, "PATH": "/usr/bin:/bin:/opt/homebrew/bin"},
     "StandardOutPath": out, "StandardErrorPath": err,
     "RunAtLoad": True, "KeepAlive": False}
plistlib.dump(d, open(path, "wb"))
PY

if ! launchctl bootstrap "gui/$UID_" "$PLIST" 2>/dev/null; then
  log "SKIP launchd に登録できない（gui/$UID_ が無い文脈） claude=$ver"; exit 0
fi
waited=0
while [ ! -s "$OUT" ] && [ "$waited" -lt "$TIMEOUT" ]; do sleep 5; waited=$((waited+5)); done

n="$(tr -d '[:space:]`' < "$OUT" 2>/dev/null | head -c 20)"
case "$n" in
  ''|*[!0-9]*)
    msg="NG 許可が効いていない可能性。出力='$(head -c 120 "$OUT" 2>/dev/null | tr '\n' ' ')' 待ち=${waited}s claude=$ver"
    log "$msg"
    osascript -e 'display notification "固定パスの claude に許可が効いていない可能性があります。ログ: claude-tcc-probe.log" with title "claude の許可確認"' >/dev/null 2>&1
    exit 1 ;;
  0) log "NG 保護フォルダの項目数が 0 claude=$ver"; exit 1 ;;
  *) log "OK 保護フォルダを読めた（項目数 ${n}） claude=${ver}"; exit 0 ;;
esac
