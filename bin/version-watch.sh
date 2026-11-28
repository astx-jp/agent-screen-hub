#!/usr/bin/env bash
# claude-remote-control version-watch
#
# 背景 (2026-09-03):
#   claude remote-control デーモン(常駐、KeepAlive)は起動時に
#   /opt/homebrew/bin/claude のシンボリックリンク解決結果を絶対パスとして
#   握ったまま動き続ける。brew upgrade で claude-code@latest の実体が
#   差し替わり、旧バージョンの Caskroom ディレクトリが消えると、
#   デーモンは古い絶対パスのまま新規セッションを spawn しようとして
#   ENOENT で毎回失敗する (デーモン自体は動いているように見えるので
#   気づきにくい)。
#
#   本スクリプトは
#     (a) claude シンボリックリンクの解決先が変わったか
#     (b) 実際に ENOENT (パス起因のspawn失敗) が host.log に出たか
#   を定期チェックし、どちらかを検知したら稼働中セッションの数に関係なく
#   `launchctl kickstart -k` でデーモンを再起動して最新バイナリを再解決させる。
#
#   kickstart はデーモン配下の稼働中セッションを切る (2026-09-03 実地確認済み)。
#   切れても resume できる一方、保留すると新規セッションを立てられない期間が
#   続くため、利用者の判断 (2026-11-04) で保留をやめた。切った件数は
#   watch.log と通知に残す。
set -uo pipefail

# リポの bin/_lib.sh は別用途(wk 共通)なので source せず、この監視に要る分だけ持つ。
# 各値は環境変数で上書きできる(tests/test_version_watch.sh が使う)。
CRC_HOME="${CRC_HOME:-$HOME/.local/claude-remote-control}"
CRC_LOG_DIR="${CRC_LOG_DIR:-$CRC_HOME/logs}"
CRC_STATUS_FILE="${CRC_STATUS_FILE:-$CRC_HOME/STATUS.md}"
CRC_HOST_LOG="${CRC_HOST_LOG:-$HOME/.local/share/claude-remote-control/host.log}"
CRC_HOST_ERR="${CRC_HOST_ERR:-$HOME/.local/share/claude-remote-control/host.err.log}"
CRC_DAEMON_LABEL="${CRC_DAEMON_LABEL:-com.$(printf '%s' "${USER:-$(id -un)}" | tr -c 'a-zA-Z0-9\n' '-').claude-remote-control}"
CRC_CLAUDE_LINK="${CRC_CLAUDE_LINK:-/opt/homebrew/bin/claude}"
CRC_HOST_PATTERN="${CRC_HOST_PATTERN:-claude remote-control --name}"

kickstart_daemon() {
  if [ -n "${CRC_KICKSTART_CMD:-}" ]; then "$CRC_KICKSTART_CMD"; else launchctl kickstart -k "gui/$(id -u)/$CRC_DAEMON_LABEL"; fi
}

ts() { TZ=Asia/Tokyo date +"%Y-%m-%dT%H:%M:%S%z"; }

log() {
  local file="$1"; shift
  mkdir -p "$CRC_LOG_DIR"
  echo "[$(ts)] $*" >>"$CRC_LOG_DIR/$file"
}

update_status() {
  local state="$1" msg="$2" now icon="❓"
  now=$(ts)
  mkdir -p "$(dirname "$CRC_STATUS_FILE")"
  case "$state" in
    ok) icon="✅" ;;
    deferred) icon="⏳" ;;
    failed) icon="❌" ;;
  esac
  {
    echo "# claude-remote-control watch status"
    echo
    echo "_Last updated: $now"
    echo
    echo "- $icon \`version-watch\` **$state** ($now) — $msg"
  } >"$CRC_STATUS_FILE"
}

notify() {
  local level="$1" title="$2" body="$3" short_body
  log notify.log "[$level] $title :: $body"
  [ -n "${CRC_NO_NOTIFY:-}" ] && return 0
  short_body=$(printf '%s' "$body" | tr '\n' ' ' | cut -c1-240)
  /usr/bin/osascript -e "display notification \"${short_body//\"/\\\"}\" with title \"claude-remote-control: ${title//\"/\\\"}\" sound name \"Funk\"" \
    >/dev/null 2>&1 || true
}

STATE_FILE="$CRC_HOME/.last-daemon-version"
CHECKPOINT_FILE="$CRC_HOME/.host-log-checkpoint"
ROTATE_MAX_BYTES=$((50 * 1024 * 1024))

rotate_if_large() {
  local path="$1"
  [ -f "$path" ] || return 0
  local size
  size=$(stat -f %z "$path" 2>/dev/null) || return 0
  if [ "$size" -gt "$ROTATE_MAX_BYTES" ]; then
    cp "$path" "$path.prev.bak" 2>/dev/null
    : >"$path"
    log watch.log "rotated $(basename "$path") (${size} bytes -> 0, backup: $(basename "$path").prev.bak)"
  fi
}

current_target=$(readlink -f "$CRC_CLAUDE_LINK" 2>/dev/null || true)
if [ -z "$current_target" ]; then
  log watch.log "claude symlink unresolved, skip this run"
  exit 0
fi

# --- ログローテーション (副次課題: host.log 肥大化対策) ---
rotate_if_large "$CRC_HOST_LOG"
rotate_if_large "$CRC_HOST_ERR"

# --- ENOENT 検知 (host.log の未走査分だけを見る) ---
host_log_size=$(stat -f %z "$CRC_HOST_LOG" 2>/dev/null || echo 0)
last_checkpoint=$(cat "$CHECKPOINT_FILE" 2>/dev/null || echo 0)
[ "$last_checkpoint" -gt "$host_log_size" ] && last_checkpoint=0  # ローテーション等でファイルが縮んだ

enoent_found=0
if [ "$host_log_size" -gt "$last_checkpoint" ]; then
  new_bytes=$((host_log_size - last_checkpoint))
  # grep -q は一致で先に終了し、tail が SIGPIPE(141) になる。pipefail 下では
  # パイプ全体が失敗扱いになり検知を取りこぼすため、件数で判定する (2026-11-03)。
  enoent_count=$(tail -c "$new_bytes" "$CRC_HOST_LOG" 2>/dev/null | grep -a -c "ENOENT.*Caskroom/claude-code" || true)
  [ "${enoent_count:-0}" -gt 0 ] && enoent_found=1
fi
echo "$host_log_size" >"$CHECKPOINT_FILE"

# --- 稼働中セッション数 (host.log の直近の Capacity: N/32 表記から) ---
# 行頭は "Capacity:" なので数字だけを取り出す (旧: grep -oE "^[0-9]+" は常に空で unknown になっていた)。
capacity=$(grep -a -oE "Capacity: [0-9]+/[0-9]+" "$CRC_HOST_LOG" 2>/dev/null | tail -1 | sed -E 's/Capacity: ([0-9]+)\/.*/\1/' || true)
if [ -z "$capacity" ]; then
  # host.log に Capacity 行が無い(ローテーション直後等)ときは、ホストの子プロセス数で代える。
  host_pid=$(pgrep -f "$CRC_HOST_PATTERN" 2>/dev/null | head -1 || true)
  if [ -n "$host_pid" ]; then
    capacity=$(pgrep -P "$host_pid" 2>/dev/null | wc -l | tr -d ' ')
  else
    capacity="unknown"
  fi
fi

last_target=$(cat "$STATE_FILE" 2>/dev/null || echo "")
if [ -z "$last_target" ]; then
  # 初回実行: 何もせずベースラインだけ記録する
  echo "$current_target" >"$STATE_FILE"
  log watch.log "baseline initialized: $current_target"
  exit 0
fi

# --- 旧版パスの保持 (2026-11-03) ---
# ホストが握っている旧版の実体パス($last_target)を brew が消しても、新規セッションの
# spawn が ENOENT にならないよう、現行版の実体ディレクトリへのシンボリックリンクを張る。
# 稼働中セッションを切らずに済む。次の更新で張り先が消えたときは張り直す。
# ホストと配下セッションが実際に握っている実体パスを集める。.last-daemon-version は
# 再起動したときしか更新されず実態とずれるため、子プロセスの起動パスも見る。
held_claude_paths() {
  local host_pid
  echo "$last_target"
  host_pid=$(pgrep -f "$CRC_HOST_PATTERN" 2>/dev/null | head -1 || true)
  [ -n "$host_pid" ] || return 0
  pgrep -P "$host_pid" 2>/dev/null | while read -r cpid; do
    ps -o command= -p "$cpid" 2>/dev/null | awk '{print $1}'
  done | grep -E '/Caskroom/claude-code' | sort -u
}

keep_old_version_path() {
  local held old_dir new_dir
  new_dir=$(dirname "$current_target")
  [ -d "$new_dir" ] || return 0
  while read -r held; do
    [ -n "$held" ] || continue
    old_dir=$(dirname "$held")
    [ "$old_dir" = "$new_dir" ] && continue
    if [ -L "$old_dir" ] && [ ! -e "$old_dir" ]; then
      # 張り先が消えて宙に浮いたリンクは張り直す
      ln -sfn "$new_dir" "$old_dir" && log watch.log "relinked old version path: $old_dir -> $new_dir"
    elif [ ! -e "$old_dir" ] && [ ! -L "$old_dir" ]; then
      ln -s "$new_dir" "$old_dir" && log watch.log "linked old version path: $old_dir -> $new_dir"
    fi
  done < <(held_claude_paths | sort -u)
}
keep_old_version_path

version_changed=0
[ "$current_target" != "$last_target" ] && version_changed=1

if [ "$enoent_found" -eq 0 ] && [ "$version_changed" -eq 0 ]; then
  exit 0
fi

if [ "$enoent_found" -eq 1 ]; then
  reason="ENOENT検知 (旧パスで新規spawnが実際に失敗している)"
else
  reason="バージョン変更検知のため再起動"
fi
if [ "$capacity" = "unknown" ]; then
  reason="${reason}。稼働中セッション数は不明 (切れたセッションは resume が必要)"
elif [ "$capacity" != "0" ]; then
  reason="${reason}。稼働中セッション${capacity}件を切って再起動した(resume が必要)"
fi

log watch.log "restarting: $reason (旧: $last_target / 新: $current_target / capacity=$capacity)"
  if kickstart_daemon 2>>"$CRC_LOG_DIR/watch.log"; then
  sleep 3
  echo "$current_target" >"$STATE_FILE"
  update_status ok "$reason / 再起動完了 ($current_target)"
  notify info "デーモン再起動完了" "$reason"
else
  update_status failed "$reason / kickstart失敗"
  notify error "デーモン再起動失敗" "kickstart -k が失敗しました。手動確認が必要です。"
fi
