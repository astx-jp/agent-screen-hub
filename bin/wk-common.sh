#!/usr/bin/env bash
# Shared helpers for wk and wk-req.  This file is sourced from the real script
# location (rather than PATH) so installed symlinks keep using the same logic.

# Load the hub config, respecting SC_CONF_FILE and WK_CONF_DIR overrides.
wk_load_hub_config() {
  WK_CONF_DIR="${WK_CONF_DIR:-$HOME/.config/sc}"
  local new_conf="${SC_CONF_FILE:-${WK_CONF_DIR:+$WK_CONF_DIR/sc.conf}}"
  new_conf="${new_conf:-$HOME/.config/sc/sc.conf}"
  SC_CONF_FILE="$new_conf"
  export SC_CONF_FILE
  if [ -f "$new_conf" ]; then . "$new_conf"; fi
  [ -z "${WK_AUTO_CHECKOUT_TIMEOUT_SEC:-}" ] || export WK_AUTO_CHECKOUT_TIMEOUT_SEC
}

wk_export_admission_config() {
  local admission_var
  for admission_var in SC_MAX_DEPTH SC_MAX_ACTIVE SC_MAX_ACTIVE_GLOBAL WK_MAX_DEPTH WK_MAX_ACTIVE WK_MAX_ACTIVE_GLOBAL; do
    [ -z "${!admission_var+x}" ] || export "$admission_var"
  done
  for admission_var in WK_CODEX_STATE_DIR WK_GEMINI_STATE_DIR; do
    if [ -n "${!admission_var:-}" ]; then export "$admission_var"; else unset "$admission_var"; fi
  done
}

# Shared caller detection is implemented in sc-admission.py for both entry points.
wk_caller_context() {
  python3 "$WK_SCRIPT_DIR/sc-admission.py" context "$@"
}

wk_admission() {
  WK_SPAWN_BASE="${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}" \
  WK_CODEX_STATE_DIR="${WK_CODEX_STATE_DIR:-$HOME/.local/share/wk-spawn/codex}" \
  WK_GEMINI_STATE_DIR="${WK_GEMINI_STATE_DIR:-$HOME/.local/share/wk-spawn/gemini}" \
  SC_MAX_DEPTH="${SC_MAX_DEPTH-${WK_MAX_DEPTH:-3}}" SC_MAX_ACTIVE="${SC_MAX_ACTIVE-${WK_MAX_ACTIVE:-8}}" \
  SC_MAX_ACTIVE_GLOBAL="${SC_MAX_ACTIVE_GLOBAL-${WK_MAX_ACTIVE_GLOBAL:-0}}" WK_SCREEN="${SCREEN:-${WK_SCREEN:-/usr/bin/screen}}" \
    python3 "$WK_SCRIPT_DIR/sc-admission.py" "$@"
}

wk_find_screen() { # stdout: configured/preferred screen binary
  local candidate
  if [ -n "${WK_SCREEN:-}" ]; then
    printf '%s\n' "$WK_SCREEN"
    return 0
  fi
  for candidate in /opt/homebrew/bin/screen /usr/local/bin/screen /usr/bin/screen; do
    [ -x "$candidate" ] && { printf '%s\n' "$candidate"; return 0; }
  done
  return 1
}

# macOS同梱のpython3(/usr/bin/python3)はPATH上で先に見つかりやすいが、長らく3.9系
# (tomllib非搭載=Python 3.11未満)に固定されている。PATH全体からpython3.NN実行系を
# 集め、バージョン番号の降順で実際に `import tomllib` できるものを探す(バージョン
# 番号を決め打ちで信用せず、毎回実動作で判定する)。見つからなければ無印の python3
# にフォールバックする(エラーにしない。tomllib依存のマージ機能だけが無効化され、
# 動作自体は継続できるため)。
wk_python3() { # stdout: tomllib importできるpython3、無ければ素のpython3にフォールバック
  if [ -n "${WK_PYTHON3:-}" ]; then
    printf '%s\n' "$WK_PYTHON3"
    return 0
  fi
  if [ -n "${WK_PYTHON3_CACHE:-}" ]; then
    printf '%s\n' "$WK_PYTHON3_CACHE"
    return 0
  fi
  local plain="" dir candidate base found=""
  local -a versioned=()
  plain="$(command -v python3 2>/dev/null)" || true
  local IFS=:
  for dir in $PATH; do
    [ -n "$dir" ] && [ -d "$dir" ] || continue
    for candidate in "$dir"/python3.[0-9] "$dir"/python3.[0-9][0-9]; do
      [ -x "$candidate" ] || continue
      base="${candidate##*/}"
      case "$base" in
        python3.[0-9]|python3.[0-9][0-9]) versioned+=("$candidate") ;;
      esac
    done
  done
  unset IFS
  if [ "${#versioned[@]}" -gt 0 ]; then
    local sorted_candidate
    while IFS= read -r sorted_candidate; do
      [ -n "$sorted_candidate" ] || continue
      if "$sorted_candidate" -c 'import tomllib' >/dev/null 2>&1; then
        found="$sorted_candidate"
        break
      fi
    done < <(printf '%s\n' "${versioned[@]}" | awk -F/ '{v=$NF; sub(/^python3\./, "", v); print v, $0}' | sort -k1,1nr | cut -d' ' -f2-)
  fi
  if [ -z "$found" ] && [ -n "$plain" ] && "$plain" -c 'import tomllib' >/dev/null 2>&1; then
    found="$plain"
  fi
  [ -n "$found" ] || found="$plain"
  [ -n "$found" ] || found="python3"
  WK_PYTHON3_CACHE="$found"
  printf '%s\n' "$found"
}

wk_session_id_for_prefix() { # $1=prefix $2=logical name -> exact screen id
  local prefix="$1" name="$2"
  "$SCREEN" -ls 2>/dev/null | awk -v target="${prefix}${name}" '
    $1 ~ /^[0-9]+\./ {
      logical=$1; sub(/^[0-9]+\./, "", logical)
      if (logical == target) { print $1; exit }
    }
  '
}

wk_current_session_id() { # $1=prefixなし論理名 -> current wk- exact screen id
  wk_session_id_for_prefix "$PFX" "$1"
}

# 既存セッションは現行名(wk-)を優先し、無ければ移行前名(rc-)へフォールバックする。
# screen -S に論理名を直接渡すと prefix 衝突で曖昧になりうるため、必ず完全な pid.name を返す。
wk_resolve_session() { # $1=prefixなし論理名 -> exact screen id / 未検出なら空
  local name="$1" hit
  hit=$(wk_current_session_id "$name")
  [ -n "$hit" ] && { printf '%s\n' "$hit"; return 0; }
  hit=$(wk_session_id_for_prefix "$LEGACY_PFX" "$name")
  [ -n "$hit" ] && { printf '%s\n' "$hit"; return 0; }
  return 1
}

# 旧wk実装(bin/wk、968行
# pid_file()・991行write_pid())が書いていたPID台帳(~/.cache/rc/sids/<name>.pid、
# 1行目 "screenサーバpid<TAB>起動時刻(ps -o lstart=)")。rc_dispatch_task_reminder.py
# の _resolve_wk_session_pid が同じフォーマットで読み、名前指定のkill/down系コマンドの
# 所有関係検査にPIDを解決する(解決できないとfail-closeで拒否される)。書くのは
# screenサーバのPID(screen -lsのPID.nameのPID部分、wk_resolve_sessionの戻り値から
# "${S%%.*}"で取れる)であり、claude子プロセスのPID(wk_wait_for_launchのWK_LAUNCH_PID)
# ではない。旧実装のwrite_pid呼び出し元はscreen_pid()(screen -lsのPID)を渡していた
# ことに加え、wk_hard_killも"${S%%.*}"(screenサーバPID)をkill対象の根として
# wk_descendant_pidsで子孫を辿っており、screenサーバPIDがこの台帳の対象として
# 一貫する。
WK_LEGACY_PID_DIR="${WK_LEGACY_PID_DIR:-$HOME/.cache/rc/sids}"
wk_legacy_pid_file() { printf '%s\n' "$WK_LEGACY_PID_DIR/$1.pid"; }
wk_write_legacy_pid() { # $1=label $2=screenサーバpid -> 0:成功 1:失敗
  local label="$1" value="$2" dir tmp started
  case "$value" in ''|*[!0-9]*) return 1;; esac
  dir="$WK_LEGACY_PID_DIR"
  mkdir -p "$dir" 2>/dev/null || return 1
  started=$(ps -p "$value" -o lstart= 2>/dev/null | sed -E 's/^[[:space:]]+|[[:space:]]+$//g')
  tmp=$(mktemp "$dir/.${label}.pid.XXXXXX") || return 1
  if printf '%s\t%s\n' "$value" "$started" > "$tmp" && mv -f "$tmp" "$(wk_legacy_pid_file "$label")"; then
    return 0
  fi
  rm -f "$tmp"
  return 1
}

wk_managed_session_filter() { # stdin: screen -ls; stdout: wk-/rc- 行
  awk -v current="${PFX:-wk-}" -v legacy="${LEGACY_PFX:-rc-}" '
    $1 ~ /^[0-9]+\./ {
      logical=$1; sub(/^[0-9]+\./, "", logical)
      if (index(logical, current) == 1 || index(logical, legacy) == 1) print
    }
  '
}

wk_managed_session_lines() { # wk-/rc- の screen -ls 行
  "$SCREEN" -ls 2>/dev/null | wk_managed_session_filter
}

wk_managed_session_ids() { # wk-/rc- の exact screen id
  wk_managed_session_lines | awk '{ print $1 }'
}

# cleanup は screen の表示文言だけで死亡を決めない。PID が存在しないことを kill(0) と
# ps の双方で確認できた時だけ dead とする。戻り値ではなく WK_CLEANUP_* に結果を入れる。
wk_cleanup_session_state() { # $1=screen -lsの1行。sets WK_CLEANUP_STATE/REASON/PID
  local line="$1" pid kill_error ps_pid ps_stat
  WK_CLEANUP_STATE="unknown"
  WK_CLEANUP_REASON="screen entry could not be parsed"
  WK_CLEANUP_PID=""
  line="${line#"${line%%[![:space:]]*}"}"
  pid=${line%%.*}
  case "$pid" in ''|*[!0-9]*) return 0;; esac
  WK_CLEANUP_PID="$pid"
  ps_pid=$(ps -p "$pid" -o pid= 2>/dev/null | tr -d '[:space:]')
  ps_stat=$(ps -p "$pid" -o stat= 2>/dev/null | tr -d '[:space:]')
  if [ -n "$ps_stat" ] && [ "${ps_stat#Z}" != "$ps_stat" ]; then
    WK_CLEANUP_STATE="dead"
    WK_CLEANUP_REASON="screen PID $pid is a zombie process"
    return 0
  fi
  if kill_error=$(kill -0 "$pid" 2>&1); then
    # screen 自身が Remote と表示している時は、PIDが見えてもローカルの生存とは断定しない。
    case "$line" in
      *"Remote or dead"*) WK_CLEANUP_REASON="screen reports Remote or dead while PID $pid exists locally" ;;
      *) WK_CLEANUP_STATE="alive"; WK_CLEANUP_REASON="screen PID $pid exists locally" ;;
    esac
    return 0
  fi
  if [ -n "$ps_pid" ]; then
    WK_CLEANUP_REASON="screen PID $pid is visible to ps but kill -0 failed"
    return 0
  fi
  case "$kill_error" in
    *"No such process"*|*"no such process"*|*"not found"*)
      WK_CLEANUP_STATE="dead"
      WK_CLEANUP_REASON="kill -0 reports no such process and ps has no PID $pid"
      ;;
    *) WK_CLEANUP_REASON="cannot verify screen PID $pid: ${kill_error:-no process result}" ;;
  esac
}

# 持ち主プロセスが死んだ screen ソケット("Remote or dead"/"Dead ???"。Macのカーネルパニック
# 再起動等で残る)を片付ける。`screen -wipe` はこの表示のソケットを消さないため自前で消す。
# 消すのは wk_cleanup_session_state が kill(0) と ps の双方で「PID 不在」を確認できた
# ソケットだけ。権限不足・PID が見える・解析不能は unknown/alive 扱いで一切触らない。
# $1=論理名(prefixなし。省略時は全 wk-/rc- ソケット)。stdout に消した screen id を1行ずつ出す。
wk_reap_dead_sockets() {
  local want="${1:-}" line id logical sock dir
  dir="${SCREENDIR:-$HOME/.screen}"
  while IFS= read -r line; do
    case "$line" in *"Dead"*|*"Remote or dead"*) ;; *) continue ;; esac
    id=$(printf '%s\n' "$line" | awk '{ print $1 }')
    logical=${id#*.}
    if [ -n "$want" ] && [ "$logical" != "${PFX}${want}" ] && [ "$logical" != "${LEGACY_PFX}${want}" ]; then
      continue
    fi
    # set -e/pipefail 下でも ps の失敗(PID不在)に巻き込まれて落ちないようにする。
    wk_cleanup_session_state "$line" || true
    [ "$WK_CLEANUP_STATE" = dead ] || continue
    sock="$dir/$id"
    [ -S "$sock" ] || continue
    rm -f -- "$sock" && printf '%s\n' "$id"
  done < <(wk_managed_session_lines)
}

# SID台帳と、その台帳が指す transcript の確認結果。読み取り専用で、旧形式や壊れた台帳は
# transcriptを推測しない。
wk_cleanup_sid_summary() { # $1=logical name -> stdout: sid=<...> transcript=<...>
  local name="$1" sid_file="$HOME/.local/share/wk-spawn/sid/$1.sid"
  if ! wk_sid_file_exact "$name"; then
    printf 'sid=absent transcript=unidentified\n'
    return 0
  fi
  if ! wk_sid_record_classify "$sid_file"; then
    printf 'sid=present transcript=unidentified (ledger cannot be safely read)\n'
    return 0
  fi
  case "$WK_SID_RECORD_CLASS" in
    valid) printf 'sid=present transcript=%s\n' "$WK_SID_OLD_JSONL" ;;
    stale) printf 'sid=present transcript=missing (%s)\n' "$WK_SID_OLD_JSONL" ;;
    *) printf 'sid=present transcript=unidentified (legacy ledger)\n' ;;
  esac
}

# wk cmd が送信確定を確認できなかった時の監査ログ。呼び出し元(自動キュー等)の
# stdout/stderrが誰にも見られずに消えても、後から `wk cmd --force` や `wk ls` の
# 警告と突き合わせられるよう永続化する(2026-09-30: 依頼が入力欄に残ったまま
# 気づかれず放置された事故を受けて追加)。
wk_log_unconfirmed_cmd() { # $1=exact screen id $2=reason $3=送信本文
  local sid="$1" reason="$2" text="$3" dir="${WK_STATE_DIR:-$HOME/.local/share/wk-spawn}" preview
  mkdir -p "$dir" 2>/dev/null || return 0
  preview=$(printf '%s' "$text" | tr '\n\r\t' ' ' | cut -c1-80)
  printf '%s\t%s\t%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$sid" "$reason" "$preview" \
    >>"$dir/wk-cmd-unconfirmed.log" 2>/dev/null
}

wk_logical_session_name() { # $1=exact screen id -> prefixなし論理名
  local logical="${1#*.}"
  case "$logical" in
    "$PFX"*) printf '%s\n' "${logical#"$PFX"}" ;;
    "$LEGACY_PFX"*) printf '%s\n' "${logical#"$LEGACY_PFX"}" ;;
    *) return 1 ;;
  esac
}

# 末尾が数字の明示名（例: oc-3、既存のfoo2/foo_v3）は呼び出し元の意図を優先する。
# 省略名だけ、wk ls と同じ wk-/rc- 管理セッション一覧から
# 同じ base-N の最大値を取り、次の番号を返す。sid台帳(sid/<name>.sid)に登録済みの
# 名前も避ける(停止後も残る台帳名を選ぶと wk new が REFUSED になるため。2026-10-03)。
# 台帳の上書き拒否(--replace-sid)自体は変えず、採番側で衝突を避けるだけ。
wk_allocate_name() { # $1=requested base name $2=suffix(省略可, xxx-n_yyyのyyy) -> allocated logical name
  local requested="$1" want_suffix="${2:-}" session_id logical prefix stem raw n max=0
  # 既に "<base>-N" または "<base>-N_<yyy>" 形式で確定済みの名前はそのまま使う
  # (wk-req/wk-spawn が採番済み名を wk new に渡す経路、および末尾が素の数字の
  # 手動連番名 project-example2 / note3 等をここで再採番しないため)。
  # yyy自体にダッシュを含む場合(例: --suffix pr-review)もbin/wkの --base-name
  # 検証(_.+ でダッシュ許容)と揃えるため、末尾要素の文字クラスは[^-]+ではなく.+にする。
  # ただし呼び出し元が --suffix を明示している時はこの早期returnを適用しない。
  # 未アンカーの判定なので、たまたま"-数字_文字列"や末尾数字の形をした素のbase名
  # (例: project-1_alpha)を渡された場合も「既に確定済み」と誤認してしまい、
  # 明示した--suffixを無言で無視してしまう(2026-09 Codexレビューで検出)。
  # --suffixが指定された時点で「新たに採番したい」という意図は明確なため、
  # 確定済み判定より優先する。
  if [ -z "$want_suffix" ] && { [[ "$requested" =~ [0-9]+$ ]] || [[ "$requested" =~ -[0-9]+_.+$ ]]; }; then
    printf '%s\n' "$requested"
    return 0
  fi

  while IFS= read -r session_id; do
    [ -n "$session_id" ] || continue
    logical="${session_id#*.}"
    for prefix in "$PFX" "$LEGACY_PFX"; do
      stem="${prefix}${requested}-"
      case "$logical" in
        "$stem"*)
          raw="${logical#"$stem"}"
          # raw は "N"（サフィックス無し）と "N_yyy"（サフィックス付き）の両方を許容し、
          # サフィックスの有無に関わらず同じbaseの連番として最大値を追う。
          if [[ "$raw" =~ ^([0-9]+)(_.*)?$ ]]; then
            n=$((10#${BASH_REMATCH[1]}))
            [ "$n" -gt "$max" ] && max="$n"
          fi
          ;;
      esac
    done
  done < <(wk_managed_session_ids)

  # Codex retains names after stop so Claude cannot reuse a durable binding.
  local codex_state_dir="${WK_CODEX_STATE_DIR:-$HOME/.local/share/wk-spawn/codex}" codex_record
  for codex_record in "$codex_state_dir"/*.json; do
    [ -f "$codex_record" ] || continue
    logical="${codex_record##*/}"; logical="${logical%.json}"
    case "$logical" in
      "$requested"-*)
        raw="${logical#"$requested"-}"
        if [[ "$raw" =~ ^([0-9]+)(_.*)?$ ]]; then
          n=$((10#${BASH_REMATCH[1]}))
          [ "$n" -gt "$max" ] && max="$n"
        fi ;;
    esac
  done

  # Gemini も停止後に名前を保持するので、同じ規則で連番を予約する。
  local gemini_state_dir="${WK_GEMINI_STATE_DIR:-$HOME/.local/share/wk-spawn/gemini}" gemini_record
  for gemini_record in "$gemini_state_dir"/*.json; do
    [ -f "$gemini_record" ] || continue
    logical="${gemini_record##*/}"; logical="${logical%.json}"
    case "$logical" in
      "$requested"-*)
        raw="${logical#"$requested"-}"
        if [[ "$raw" =~ ^([0-9]+)(_.*)?$ ]]; then
          n=$((10#${BASH_REMATCH[1]}))
          [ "$n" -gt "$max" ] && max="$n"
        fi ;;
    esac
  done

  # sid台帳の直下 <base>-N[_yyy].sid も最大連番に含める(generations/等の
  # サブディレクトリは対象外。壊れたsid・dangling symlinkも名前は予約済みとみなす)。
  local sid_dir="$HOME/.local/share/wk-spawn/sid" sid_file
  for sid_file in "$sid_dir/$requested"-*.sid; do
    [ -e "$sid_file" ] || [ -L "$sid_file" ] || continue
    logical="${sid_file##*/}"; logical="${logical%.sid}"
    raw="${logical#"$requested"-}"
    if [[ "$raw" =~ ^([0-9]+)(_.*)?$ ]]; then
      n=$((10#${BASH_REMATCH[1]}))
      [ "$n" -gt "$max" ] && max="$n"
    fi
  done

  # Unknown launches retain their names even if no screen or SID is visible.
  local admission_name admission_fold requested_fold
  requested_fold=$(printf '%s' "$requested" | LC_ALL=C tr '[:upper:]' '[:lower:]')
  while IFS= read -r admission_name; do
    admission_fold=$(printf '%s' "$admission_name" | LC_ALL=C tr '[:upper:]' '[:lower:]')
    case "$admission_fold" in
      "$requested_fold"-*)
        raw="${admission_fold#"$requested_fold"-}"
        if [[ "$raw" =~ ^([0-9]+)(_.*)?$ ]]; then
          n=$((10#${BASH_REMATCH[1]}))
          [ "$n" -gt "$max" ] && max="$n"
        fi ;;
    esac
  done < <(if [ -f "${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}/tree.json" ] || [ -f "${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}/reservations.json" ]; then
    WK_SCRIPT_DIR="${WK_SCRIPT_DIR:-$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)}" wk_admission unverified-names
  fi)

  # 大小文字だけ違う台帳名と重なる名前は、sc new が「case-colliding」で必ず拒否する。
  # 上の連番集計は大小文字を区別するので、選んだ名前が重なる時だけ次の番号へ進める。
  local sid_names candidate
  sid_names=$(ls -1A "$sid_dir" 2>/dev/null | LC_ALL=C tr '[:upper:]' '[:lower:]')
  while :; do
    candidate="$requested-$((max + 1))${want_suffix:+_$want_suffix}"
    LC_ALL=C grep -Fqx -e "$(printf '%s.sid' "$candidate" | LC_ALL=C tr '[:upper:]' '[:lower:]')" <<< "$sid_names" || break
    max=$((max + 1))
  done
  printf '%s\n' "$candidate"
}

wk_sid_file_exact() { # $1=name -> 標準sid stateが大小文字も含めた実ファイル名で存在すれば0
  local name="${1:-}" sid_dir="$HOME/.local/share/wk-spawn/sid"
  [ -n "$name" ] && [ -f "$sid_dir/$name.sid" ] || return 1
  ls -1A "$sid_dir" 2>/dev/null | LC_ALL=C grep -F -x -e "$name.sid" >/dev/null
}

# stdout: sid stateに記録された起動時cwd。記録が無い/壊れている場合は何も
# 推測しない。restart/sessionsは名前からprojects.confを逆引きする前にこれを使う。
wk_sid_recorded_dir() { # $1=name
  local name="${1:-}" sid_dir="$HOME/.local/share/wk-spawn/sid" sid_file dir
  wk_sid_file_exact "$name" || return 1
  sid_file="$sid_dir/$name.sid"
  dir=$(awk -F '\t' '
    NR == 1 && (NF == 2 || NF == 4 || NF == 5) && $2 ~ /^\// { print $2; found=1; next }
    { bad=1 }
    END { exit(NR == 1 && found && !bad ? 0 : 1) }
  ' "$sid_file" 2>/dev/null) || return 1
  [ -n "$dir" ] && [ -d "$dir" ] || return 1
  # Preserve the recorded spelling.  `sessions` derives Claude's project key
  # from it, while `restart` performs its own physical-path normalization.
  printf '%s\n' "$dir"
}

wk_project_agent() { # $1=projects.conf alias
  local name="$1" names dir agent rest alias
  local -a aliases
  [ -f "$WK_PROJECTS_CONF" ] || return 0
  while IFS='|' read -r names dir agent rest || [ -n "$names" ]; do
    case "$names" in ''|'#'*) continue;; esac
    IFS=',' read -ra aliases <<<"$names"
    for alias in "${aliases[@]}"; do
      if [ "${alias// /}" = "$name" ]; then
        printf '%s\n' "$agent"
        return 0
      fi
    done
  done < "$WK_PROJECTS_CONF"
}

# The third SID field is "-" or an absolute config path for Claude. The
# reserved value "agy" selects Antigravity. The old "gemini" value in a
# screen SID record also denotes Antigravity, since Gemini CLI uses JSON.
wk_is_agy() { # $1=logical name
  local file="$HOME/.local/share/wk-spawn/sid/$1.sid"
  wk_sid_name_valid "$1" && [ ! -L "$file" ] && wk_sid_file_exact "$1" || return 1
  case "$(cut -f3 "$file")" in agy|gemini) return 0;; *) return 1;; esac
}

wk_agy_bin() { # sc.conf can override PATH lookup for the spawner
  local bin
  bin=$(command -v "${WK_AGY_BIN:-agy}") || return 1
  [[ "$bin" = /* ]] && [ -x "$bin" ] || return 1
  printf '%s\n' "$bin"
}

wk_agy_uuid_valid() {
  [[ "${1:-}" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$ ]]
}

wk_agy_db() { # $1=validated conversation UUID
  printf '%s/.gemini/antigravity-cli/conversations/%s.db\n' "$HOME" "$1"
}

wk_agy_log() { # $1=launch id [$2=recorded agent]
  local log_dir=agy
  [[ "$1" =~ ^[0-9]+-[0-9]+-[0-9]+$ ]] || return 1
  [ "${2:-}" != gemini ] || log_dir=gemini
  printf '%s/.local/share/wk-spawn/%s/%s.log\n' "$HOME" "$log_dir" "$1"
}

wk_agy_observed_sid() { # $1=launch id [$2=recorded agent]; only accept an unambiguous ID
  local log sid db
  log=$(wk_agy_log "$1" "${2:-}") || return 1
  [ -f "$log" ] && [ ! -L "$log" ] || return 1
  sid=$(sed -nE 's/^.*\] Starting conversation update stream for ([0-9a-f-]+)[[:space:]]*$/\1/p' "$log" | sort -u)
  wk_agy_uuid_valid "$sid" || return 1
  db=$(wk_agy_db "$sid")
  [ -f "$db" ] && [ -r "$db" ] && [ ! -L "$db" ] || return 1
  printf '%s\n' "$sid"
}

wk_agy_resolve_sid() { # $1=name [$2=name lock already held]; promote a pending binding
  local name="$1" ledger="$HOME/.local/share/wk-spawn/sid" record sid dir config launch binding
  wk_is_agy "$name" || return 1
  record="$ledger/$name.sid"
  IFS=$'\t' read -r sid dir config launch binding < "$record" || return 1
  if wk_agy_uuid_valid "$sid"; then
    local db
    db=$(wk_agy_db "$sid")
    [ -f "$db" ] && [ -r "$db" ] && [ ! -L "$db" ] || return 1
    printf '%s\n' "$sid"
    return 0
  fi
  [ "$sid" = "pending-$launch" ] || return 1
  sid=$(wk_agy_observed_sid "$launch" "$config") || return 1
  (
    # Bash 3.2 can discard function locals before running the EXIT trap.
    # Keep the lock paths in subshell-scoped variables.
    promotion_name_lock=""
    promotion_identity_lock=""
    trap 'wk_sid_lock_release "$promotion_identity_lock"; wk_sid_lock_release "$promotion_name_lock"' EXIT
    trap 'exit 1' HUP INT QUIT TERM
    if [ "${2:-}" != 1 ]; then
      wk_sid_lock_acquire "$ledger" "$name" || exit 1
      promotion_name_lock="$WK_SID_LOCK_PATH"
    fi
    local current_sid current_dir current_config current_launch current_binding
    IFS=$'\t' read -r current_sid current_dir current_config current_launch current_binding < "$record" || exit 1
    [ "$current_dir" = "$dir" ] && [ "$current_launch" = "$launch" ] || exit 1
    if [ "$current_sid" != "$sid" ]; then
      [ "$current_sid" = "pending-$launch" ] && [ "$current_binding" = "$binding" ] \
        && [ "$current_config" = "$config" ] || exit 1
      wk_sid_binding_matches_current "$ledger" "$name" "$binding" || exit 1
      wk_sid_identity_lock_acquire "$ledger" "$sid" || exit 1
      promotion_identity_lock="$WK_SID_IDENTITY_LOCK_PATH"
      [ -z "$(wk_sid_find_alias "$ledger" "$sid" "$name" agy)" ] || exit 1
      wk_sid_generation_next_id
      local generation="agy-$launch-$WK_SID_GENERATION_ID"
      wk_sid_binding_create "$ledger" "$name" "$generation" "$sid" "$dir" agy "$launch" || exit 1
      wk_sid_publish_atomic "$ledger" "$name" "$sid" "$dir" agy "$launch" "$generation" || exit 1
    elif [ "$current_config" != agy ] && [ "$current_config" != "$config" ]; then
      exit 1
    fi
    printf '%s\n' "$sid"
  )
}

wk_agy_effort_valid() {
  case "${1:-}" in low|medium|high|xhigh|max) return 0;; *) return 1;; esac
}

# SID state is a durable logical-name -> transcript identity binding.  These
# helpers deliberately fail closed: a broken record or an uncertain lock is
# an operator-recovery problem, never permission to replace a binding.
wk_sid_name_valid() { # $1=name
  case "${1:-}" in ''|*[!A-Za-z0-9_-]*) return 1;; esac
  return 0
}

wk_sid_lock_probe_owner() { # $1=lock dir; sets WK_SID_LOCK_OWNER_{STATE,RECORD,PID}
  local lock_path="$1" owner_file owner_record owner_pid owner_epoch owner_start owner_extra
  local owner_lines owner_alive="" kill_error="" current_start
  WK_SID_LOCK_OWNER_STATE="invalid"
  WK_SID_LOCK_OWNER_RECORD=""
  WK_SID_LOCK_OWNER_PID=""
  owner_file="$lock_path/owner"
  [ -d "$lock_path" ] && [ ! -L "$lock_path" ] \
    && [ -f "$owner_file" ] && [ ! -L "$owner_file" ] || return 1
  owner_record=$(LC_ALL=C cat "$owner_file" 2>/dev/null) || return 1
  case "$owner_record" in *$'\n'*) return 1;; esac
  owner_lines=$(LC_ALL=C wc -l < "$owner_file" 2>/dev/null | tr -d ' ') || return 1
  [ "$owner_lines" = "1" ] || return 1
  IFS=$'\t' read -r owner_pid owner_epoch owner_start owner_extra <<< "$owner_record"
  [[ "$owner_pid" =~ ^[1-9][0-9]*$ ]] || return 1
  [[ "$owner_epoch" =~ ^[0-9]+$ ]] || return 1
  [ -n "$owner_start" ] && [ -z "$owner_extra" ] || return 1
  WK_SID_LOCK_OWNER_RECORD="$owner_record"
  WK_SID_LOCK_OWNER_PID="$owner_pid"

  if kill_error=$(LC_ALL=C kill -0 "$owner_pid" 2>&1); then
    owner_alive=1
  fi
  if current_start=$(LC_ALL=C TZ=UTC ps -o lstart= -p "$owner_pid" 2>/dev/null); then
    current_start=$(printf '%s' "$current_start" | sed 's/^ *//;s/ *$//')
    [ -n "$current_start" ] && owner_alive=1
  else
    current_start=""
  fi
  if [ -z "$owner_alive" ]; then
    # kill(2)'s ESRCH is positive evidence that the PID does not exist.  Other
    # failures (for example EPERM), including a failed/empty ps fallback, leave
    # the owner's state unknown and must keep the lock.
    case "$kill_error" in
      *"No such process"*) WK_SID_LOCK_OWNER_STATE="dead" ;;
      *) WK_SID_LOCK_OWNER_STATE="unknown" ;;
    esac
    return 0
  fi
  # A live process with a different start time is a reused PID, not this lock's
  # owner.  If either generation is unavailable, fail closed and keep the lock.
  if [ "$owner_start" != "unknown" ] && [ -n "$current_start" ] \
    && [ "$owner_start" != "$current_start" ]; then
    WK_SID_LOCK_OWNER_STATE="reused"
  else
    WK_SID_LOCK_OWNER_STATE="live"
  fi
}

wk_sid_lock_owner_is_stale() { # $1=lock dir; 0 only for a conclusively dead/reused owner
  wk_sid_lock_probe_owner "$1" || return 1
  case "$WK_SID_LOCK_OWNER_STATE" in dead|reused) return 0;; esac
  return 1
}

wk_sid_lock_describe() { # $1=lock dir; stdout: operator-facing state; sets WK_SID_LOCK_OWNER_STATE
  local lock_path="$1" reclaim_path="$1/.reclaim" reclaim_entries
  WK_SID_LOCK_OWNER_STATE="absent"
  printf 'LOCK %s\n' "$lock_path"
  if [ ! -e "$lock_path" ] && [ ! -L "$lock_path" ]; then
    printf '  state: absent\n'
    return 0
  fi
  if [ ! -d "$lock_path" ] || [ -L "$lock_path" ]; then
    printf '  state: unsafe (not a real lock directory)\n'
    WK_SID_LOCK_OWNER_STATE="unsafe"
    return 1
  fi
  if ! wk_sid_lock_probe_owner "$lock_path"; then
    printf '  owner: unreadable or malformed\n'
  else
    printf '  owner: %q\n' "$WK_SID_LOCK_OWNER_RECORD"
    case "$WK_SID_LOCK_OWNER_STATE" in
      live) printf '  probe: PID %s is live\n' "$WK_SID_LOCK_OWNER_PID" ;;
      reused) printf '  probe: PID %s is live but has a different start time (reused PID)\n' "$WK_SID_LOCK_OWNER_PID" ;;
      dead) printf '  probe: PID %s is conclusively absent\n' "$WK_SID_LOCK_OWNER_PID" ;;
      unknown) printf '  probe: PID %s could not be checked\n' "$WK_SID_LOCK_OWNER_PID" ;;
    esac
  fi
  if [ -e "$reclaim_path" ] || [ -L "$reclaim_path" ]; then
    reclaim_entries=$(find "$reclaim_path" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null || true)
    if [ -d "$reclaim_path" ] && [ ! -L "$reclaim_path" ] && [ -z "$reclaim_entries" ]; then
      printf '  cleanup: empty .reclaim directory remains\n'
    else
      printf '  cleanup: .reclaim is not safely removable\n'
    fi
  fi
}

wk_sid_lock_force_release_ready() { # $1=lock dir; validates a normal lock + empty .reclaim
  local lock_path="$1" owner_path="$1/owner" reclaim_path="$1/.reclaim" unexpected reclaim_entries
  [ -d "$lock_path" ] && [ ! -L "$lock_path" ] || return 1
  unexpected=$(find "$lock_path" -mindepth 1 -maxdepth 1 \
    ! -name owner ! -name .reclaim -print -quit 2>/dev/null) || return 1
  [ -z "$unexpected" ] || return 1
  if [ -e "$owner_path" ] || [ -L "$owner_path" ]; then
    [ -f "$owner_path" ] && [ ! -L "$owner_path" ] || return 1
  fi
  if [ -e "$reclaim_path" ] || [ -L "$reclaim_path" ]; then
    [ -d "$reclaim_path" ] && [ ! -L "$reclaim_path" ] || return 1
    reclaim_entries=$(find "$reclaim_path" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null) || return 1
    [ -z "$reclaim_entries" ] || return 1
  fi
}

wk_sid_lock_force_release() { # $1=lock dir; removes only a stale normal lock + empty .reclaim
  local lock_path="$1" reclaim_path="$1/.reclaim"
  wk_sid_lock_force_release_ready "$lock_path" || return 1
  # `wk unlock` is intentionally a break-glass operation, not a lock protocol.
  # Recheck immediately before removal so a lock that became live after
  # its displayed/preflight state is left alone.  A tiny race still remains
  # between this check and rm(1); callers must report that honestly.
  wk_sid_lock_owner_is_stale "$lock_path" || return 2
  if [ -e "$reclaim_path" ] || [ -L "$reclaim_path" ]; then
    rmdir "$reclaim_path" 2>/dev/null || return 1
  fi
  wk_sid_lock_release "$lock_path"
}

wk_sid_lock_reclaim_stale() { # $1=lock dir
  local lock_path="$1" owner_file="$1/owner" reclaim_dir="$1/.reclaim"
  local owner_before owner_after unexpected
  wk_sid_lock_owner_is_stale "$lock_path" || return 1
  owner_before=$(LC_ALL=C cat "$owner_file" 2>/dev/null) || return 1
  # Keep the lock directory present while validating/removing it so a fresh
  # owner cannot be created between the stale-owner check and reclamation.
  mkdir "$reclaim_dir" 2>/dev/null || return 1
  owner_after=$(LC_ALL=C cat "$owner_file" 2>/dev/null) || {
    rmdir "$reclaim_dir" 2>/dev/null || true
    return 1
  }
  if [ "$owner_before" != "$owner_after" ] || ! wk_sid_lock_owner_is_stale "$lock_path"; then
    rmdir "$reclaim_dir" 2>/dev/null || true
    return 1
  fi
  unexpected=$(find "$lock_path" -mindepth 1 -maxdepth 1 \
    ! -name owner ! -name .reclaim -print -quit 2>/dev/null) || {
    rmdir "$reclaim_dir" 2>/dev/null || true
    return 1
  }
  if [ -n "$unexpected" ]; then
    rmdir "$reclaim_dir" 2>/dev/null || true
    return 1
  fi
  rm -f "$owner_file" 2>/dev/null || {
    rmdir "$reclaim_dir" 2>/dev/null || true
    return 1
  }
  rmdir "$reclaim_dir" 2>/dev/null || return 1
  rmdir "$lock_path" 2>/dev/null
}

# Turn a filesystem error into a caller-facing reason.  Permission errors are
# called out explicitly: an agent running inside a write-restricted sandbox
# cannot create ~/.local/share/wk-spawn/sid/.locks entries, and retrying will
# never help (2026-11-24, GPT dots saw only "busy ... retry").
wk_sid_lock_err_reason() { # $1=raw error text; stdout: text after the last ": " (path excluded)
  printf '%s' "$1" | LC_ALL=C sed -n '1{s/^.*: //;p;}'
}

wk_sid_lock_fs_error() { # $1=what $2=path $3=raw error text
  local what="$1" path="$2" raw="$3" reason
  reason=$(wk_sid_lock_err_reason "$raw")
  [ -n "$reason" ] || reason="unknown error"
  WK_SID_LOCK_ERROR="cannot $what $path: $reason"
  # Classify on the reason only: the path itself may contain these words.
  case "$reason" in
    *"Permission denied"*|*"Operation not permitted"*|*"Read-only file system"*)
      WK_SID_LOCK_ERROR="$WK_SID_LOCK_ERROR (this process cannot write the wk ledger; if running inside a sandbox, rerun outside it — retrying will not help)";;
  esac
}

# On failure WK_SID_LOCK_ERROR says why: a filesystem error (returned at once,
# no retry) or a lock held by another process past the timeout.
wk_sid_lock_acquire() { # $1=sid dir $2=name; sets WK_SID_LOCK_PATH
  local sid_dir="$1" name="$2" timeout="${WK_SID_LOCK_TIMEOUT_SEC:-5}" locks deadline now owner_start lock_err holder
  WK_SID_LOCK_ERROR=""
  wk_sid_name_valid "$name" || { WK_SID_LOCK_ERROR="invalid lock name: $name"; return 1; }
  case "$timeout" in ''|*[!0-9]*) timeout=5;; esac
  locks="$sid_dir/.locks"
  if ! lock_err=$(LC_ALL=C mkdir -p "$locks" 2>&1); then
    wk_sid_lock_fs_error "create lock directory" "$locks" "$lock_err"
    return 1
  fi
  if ! lock_err=$(LC_ALL=C chmod 700 "$locks" 2>&1); then
    wk_sid_lock_fs_error "chmod lock directory" "$locks" "$lock_err"
    return 1
  fi
  WK_SID_LOCK_PATH="$locks/$name.lock"
  deadline=$(( $(date +%s) + timeout ))
  while ! lock_err=$(LC_ALL=C mkdir "$WK_SID_LOCK_PATH" 2>&1); do
    # Only EEXIST means another holder; anything else (EACCES, EPERM, EROFS,
    # ENOSPC ...) will not clear by waiting, so report it instead of spinning.
    case "$(wk_sid_lock_err_reason "$lock_err")" in
      "File exists") ;;
      *) wk_sid_lock_fs_error "create lock" "$WK_SID_LOCK_PATH" "$lock_err"; return 1;;
    esac
    if wk_sid_lock_reclaim_stale "$WK_SID_LOCK_PATH"; then
      continue
    fi
    now=$(date +%s)
    if [ "$now" -ge "$deadline" ]; then
      # Reuse the owner probe: it refuses FIFOs/symlinks, so this diagnostic
      # cannot block on a malformed owner entry.
      holder="unknown"
      if wk_sid_lock_probe_owner "$WK_SID_LOCK_PATH" >/dev/null 2>&1; then
        holder="$WK_SID_LOCK_OWNER_PID"
      fi
      WK_SID_LOCK_ERROR="lock $WK_SID_LOCK_PATH is held by pid $holder (waited ${timeout}s); retry"
      return 1
    fi
    sleep 0.05
  done
  owner_start=$(LC_ALL=C TZ=UTC ps -o lstart= -p "$$" 2>/dev/null | sed 's/^ *//;s/ *$//')
  umask 077
  if ! lock_err=$( { LC_ALL=C printf '%s\t%s\t%s\n' "$$" "$(date +%s)" "${owner_start:-unknown}" > "$WK_SID_LOCK_PATH/owner"; } 2>&1); then
    wk_sid_lock_fs_error "write lock owner" "$WK_SID_LOCK_PATH/owner" "$lock_err"
    rmdir "$WK_SID_LOCK_PATH" 2>/dev/null || true
    return 1
  fi
  chmod 600 "$WK_SID_LOCK_PATH/owner" 2>/dev/null || true
}

wk_sid_lock_release() { # $1=lock dir
  local lock_path="${1:-}"
  [ -n "$lock_path" ] || return 0
  rm -f "$lock_path/owner" 2>/dev/null || return 1
  rmdir "$lock_path" 2>/dev/null
}

# Different logical names can still target the same transcript.  Map the SID to
# the existing lock namespace so alias-check + publish can be serialized across
# names without exposing the SID itself as an unbounded/path-sensitive filename.
wk_sid_identity_lock_acquire() { # $1=sid dir $2=sid; sets WK_SID_LOCK_PATH
  local sid_dir="$1" sid="$2" digest shasum_bin="${WK_SHASUM_BIN:-/usr/bin/shasum}"
  WK_SID_IDENTITY_LOCK_PATH=""
  WK_SID_LOCK_ERROR=""
  [ -n "$sid" ] || return 1
  [ -x "$shasum_bin" ] || return 1
  digest=$(printf '%s' "$sid" | "$shasum_bin" -a 256 2>/dev/null | awk 'NR == 1 { print $1 }') || return 1
  [[ "$digest" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
  wk_sid_lock_acquire "$sid_dir" "__sid_${digest}" || return 1
  WK_SID_IDENTITY_LOCK_PATH="$WK_SID_LOCK_PATH"
}

# Automatic numbering is a base-wide critical section, distinct from the
# logical-name lock used by SID publication.  Callers retain this lock from
# allocation until the selected screen has actually started.
wk_sid_base_lock_acquire() { # $1=sid dir $2=base; sets WK_SID_BASE_LOCK_PATH
  local sid_dir="$1" base="$2" digest shasum_bin="${WK_SHASUM_BIN:-/usr/bin/shasum}"
  WK_SID_BASE_LOCK_PATH=""
  WK_SID_LOCK_ERROR=""
  wk_sid_name_valid "$base" || { WK_SID_LOCK_ERROR="invalid name: $base"; return 1; }
  [ -x "$shasum_bin" ] || { WK_SID_LOCK_ERROR="$shasum_bin is not executable"; return 1; }
  digest=$(printf '%s' "$base" | "$shasum_bin" -a 256 2>/dev/null | awk 'NR == 1 { print $1 }') || { WK_SID_LOCK_ERROR="cannot hash name with $shasum_bin"; return 1; }
  [[ "$digest" =~ ^[0-9a-fA-F]{64}$ ]] || { WK_SID_LOCK_ERROR="cannot hash name with $shasum_bin"; return 1; }
  wk_sid_lock_acquire "$sid_dir" "__base_${digest}" || return 1
  WK_SID_BASE_LOCK_PATH="$WK_SID_LOCK_PATH"
}

wk_sid_record_snapshot() { # $1=sid dir $2=name $3=destination; sets WK_SID_RECORD_STATE
  local sid_dir="$1" name="$2" snapshot="$3" entries exact folded target
  WK_SID_RECORD_STATE=""
  wk_sid_name_valid "$name" || return 1
  entries=$(ls -1A "$sid_dir" 2>/dev/null) || return 1
  target="$name.sid"
  exact=$(printf '%s\n' "$entries" | LC_ALL=C grep -F -x -e "$target" || true)
  if [ -z "$exact" ]; then
    # APFS may be case-insensitive.  Do not let a differently-cased existing
    # pathname turn an intended new binding into an implicit overwrite.
    folded=$(printf '%s\n' "$entries" | LC_ALL=C grep -i -F -x -e "$target" || true)
    [ -z "$folded" ] || return 1
    WK_SID_RECORD_STATE="absent"
    return 0
  fi
  [ ! -L "$sid_dir/$target" ] && [ -f "$sid_dir/$target" ] && [ -r "$sid_dir/$target" ] || return 1
  cp -p "$sid_dir/$target" "$snapshot" || return 1
  WK_SID_RECORD_STATE="present"
}

wk_sid_snapshot_matches() { # $1=sid dir $2=name $3=initial state $4=snapshot
  local sid_dir="$1" name="$2" initial="$3" snapshot="$4" check check_state
  check="${snapshot}.check.$$"
  rm -f "$check"
  wk_sid_record_snapshot "$sid_dir" "$name" "$check" || { rm -f "$check"; return 1; }
  check_state="$WK_SID_RECORD_STATE"
  if [ "$initial" != "$check_state" ]; then
    rm -f "$check"
    return 1
  fi
  if [ "$initial" = "present" ] && ! cmp -s "$snapshot" "$check"; then
    rm -f "$check"
    return 1
  fi
  rm -f "$check"
}

wk_sid_record_classify() { # $1=snapshot; sets WK_SID_OLD_* and WK_SID_RECORD_CLASS(valid|stale|legacy)
  local snapshot="$1" fields sid dir config launch binding root enc pdir jsonl
  WK_SID_RECORD_CLASS=""
  WK_SID_OLD_SID=""
  WK_SID_OLD_DIR=""
  WK_SID_OLD_CONFIG=""
  WK_SID_OLD_BINDING_ID=""
  WK_SID_OLD_JSONL=""
  fields=$(awk -F '\t' 'NR != 1 || (NF != 2 && NF != 4 && NF != 5) { bad=1 } END { if (NR == 1 && !bad) print NF; else exit 1 }' "$snapshot") || return 1
  sid=$(cut -f1 "$snapshot" 2>/dev/null) || return 1
  dir=$(cut -f2 "$snapshot" 2>/dev/null) || return 1
  config=$(cut -f3 "$snapshot" 2>/dev/null) || return 1
  launch=$(cut -f4 "$snapshot" 2>/dev/null) || return 1
  binding=$(cut -f5 "$snapshot" 2>/dev/null) || return 1
  case "$sid" in ''|.|*/*|*$'\n'*|*$'\r'*) return 1;; esac
  case "$dir" in /*) ;; *) return 1;; esac
  if [ "$fields" = "2" ]; then
    # 旧2列形式はconfig rootやtranscriptの存在を推測しない。明示的な差し替え時だけ、
    # 呼び出し元が4列形式へ移行できるようにする。
    WK_SID_RECORD_CLASS="legacy"
    WK_SID_OLD_SID="$sid"
    WK_SID_OLD_DIR="$dir"
    return 0
  fi
  if [ "$fields" = "5" ]; then
    wk_sid_binding_id_valid "$binding" || return 1
    WK_SID_OLD_BINDING_ID="$binding"
  fi
  if [ "$config" = agy ] || [ "$config" = gemini ]; then
    WK_SID_OLD_SID="$sid"
    WK_SID_OLD_DIR="$dir"
    WK_SID_OLD_CONFIG=agy
    if [ "$sid" = "pending-$launch" ] && wk_agy_log "$launch" "$config" >/dev/null; then
      WK_SID_RECORD_CLASS="pending"
      return 0
    fi
    wk_agy_uuid_valid "$sid" || return 1
    WK_SID_OLD_JSONL=$(wk_agy_db "$sid")
    if [ -e "$WK_SID_OLD_JSONL" ] || [ -L "$WK_SID_OLD_JSONL" ]; then
      [ -f "$WK_SID_OLD_JSONL" ] && [ -r "$WK_SID_OLD_JSONL" ] && [ ! -L "$WK_SID_OLD_JSONL" ] || return 1
      WK_SID_RECORD_CLASS="valid"
    else
      WK_SID_RECORD_CLASS="stale"
    fi
    return 0
  fi
  case "$config" in -) root="$HOME/.claude";; /*) root="$config";; *) return 1;; esac
  [ -d "$root" ] && [ -r "$root" ] && [ -x "$root" ] || return 1
  enc=$(wk_encode_project_key "$dir")
  pdir="$root/projects/$enc"
  # A missing project directory is a demonstrably missing transcript.  An
  # existing directory that cannot be traversed is not.
  if [ -e "$root/projects" ]; then
    [ -d "$root/projects" ] && [ -r "$root/projects" ] && [ -x "$root/projects" ] || return 1
  fi
  if [ -e "$pdir" ]; then
    [ -d "$pdir" ] && [ -r "$pdir" ] && [ -x "$pdir" ] || return 1
  fi
  jsonl="$pdir/$sid.jsonl"
  if [ -e "$jsonl" ] || [ -L "$jsonl" ]; then
    [ ! -L "$jsonl" ] && [ -f "$jsonl" ] && [ -r "$jsonl" ] || return 1
    WK_SID_RECORD_CLASS="valid"
  else
    WK_SID_RECORD_CLASS="stale"
  fi
  WK_SID_OLD_SID="$sid"
  WK_SID_OLD_DIR="$dir"
  WK_SID_OLD_CONFIG="$config"
  WK_SID_OLD_JSONL="$jsonl"
}

wk_sid_publish_atomic() { # $1=sid dir $2=name $3=sid $4=dir $5=config $6=launch id [$7=binding id]
  local sid_dir="$1" name="$2" sid="$3" dir="$4" config="$5" launch="$6" binding="${7:-}" tmp
  wk_sid_name_valid "$name" || return 1
  [ -z "$binding" ] || wk_sid_binding_id_valid "$binding" || return 1
  umask 077
  tmp=$(mktemp "$sid_dir/.${name}.sid.tmp.XXXXXX") || return 1
  if [ -n "$binding" ]; then
    printf '%s\t%s\t%s\t%s\t%s\n' "$sid" "$dir" "$config" "$launch" "$binding" > "$tmp" || { rm -f "$tmp"; return 1; }
  else
    printf '%s\t%s\t%s\t%s\n' "$sid" "$dir" "$config" "$launch" > "$tmp" || { rm -f "$tmp"; return 1; }
  fi
  if ! chmod 600 "$tmp" || ! mv -f "$tmp" "$sid_dir/$name.sid"; then
    rm -f "$tmp"
    return 1
  fi
}

wk_sid_generation_store_prepare() { # $1=sid dir; stdout: generations dir
  local sid_dir="$1" generations="$1/generations"
  if [ -e "$generations" ] || [ -L "$generations" ]; then
    [ -d "$generations" ] && [ ! -L "$generations" ] || return 1
  else
    mkdir "$generations" || return 1
  fi
  chmod 700 "$generations" 2>/dev/null || return 1
  printf '%s\n' "$generations"
}

wk_sid_generation_next_id() { # sets WK_SID_GENERATION_ID; unique for repeated calls in one process
  WK_SID_GENERATION_SEQ=$((${WK_SID_GENERATION_SEQ:-0} + 1))
  WK_SID_GENERATION_ID="$(date +%s)-$$-${WK_SID_GENERATION_SEQ}"
}

wk_sid_binding_id_valid() { # $1=binding id
  case "${1:-}" in ''|*[!A-Za-z0-9_-]*) return 1;; esac
}

wk_sid_binding_path() { # $1=sid dir $2=binding id -> path
  local sid_dir="$1" binding="$2"
  wk_sid_binding_id_valid "$binding" || return 1
  printf '%s/generations/%s.sid\n' "$sid_dir" "$binding"
}

wk_sid_generation_path() { # $1=sid dir $2=name $3=generation -> path
  local sid_dir="$1" name="$2" generation="$3" binding_path
  wk_sid_name_valid "$name" || return 1
  case "$generation" in ''|*[!A-Za-z0-9_-]*) return 1;; esac
  binding_path=$(wk_sid_binding_path "$sid_dir" "$generation") || return 1
  if [ -e "$binding_path" ] || [ -L "$binding_path" ]; then
    printf '%s\n' "$binding_path"
    return 0
  fi
  printf '%s/generations/%s.%s.sid\n' "$sid_dir" "$name" "$generation"
}

# Publish a complete immutable file with link(2), which refuses an existing
# destination.  The hidden staging inode is not a generation and is removed
# after the link succeeds; a named generation is never overwritten or deleted.
wk_sid_generation_install_file() { # $1=generations dir $2=final path $3=source file
  local generations="$1" target="$2" source="$3" tmp
  [ ! -e "$target" ] && [ ! -L "$target" ] || return 2
  umask 077
  tmp=$(mktemp "$generations/.generation.tmp.XXXXXX") || return 1
  if ! cp "$source" "$tmp" || ! chmod 600 "$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  if ! ln "$tmp" "$target" 2>/dev/null; then
    rm -f "$tmp"
    [ -e "$target" ] || [ -L "$target" ] && return 2
    return 1
  fi
  rm -f "$tmp" || return 1
}

wk_sid_archive_snapshot_generation() { # $1=sid dir $2=name $3=snapshot; sets WK_SID_ARCHIVE_GENERATION_PATH
  local sid_dir="$1" name="$2" snapshot="$3" generations digest target rc fields binding
  local snapshot_sid snapshot_dir snapshot_config snapshot_launch snapshot_binding
  local record_sid record_dir record_config record_launch record_binding record_name
  local shasum_bin="${WK_SHASUM_BIN:-/usr/bin/shasum}"
  WK_SID_ARCHIVE_GENERATION_PATH=""
  generations=$(wk_sid_generation_store_prepare "$sid_dir") || return 1
  [ -f "$snapshot" ] && [ ! -L "$snapshot" ] && [ -r "$snapshot" ] || return 1
  fields=$(awk -F '\t' 'NR == 1 { print NF; exit }' "$snapshot" 2>/dev/null) || return 1
  if [ "$fields" = "5" ]; then
    binding=$(cut -f5 "$snapshot" 2>/dev/null)
    target=$(wk_sid_binding_path "$sid_dir" "$binding") || return 1
    [ -f "$target" ] && [ ! -L "$target" ] || return 1
    awk -F '\t' 'NR != 1 || NF != 6 { bad=1 } END { exit(NR == 1 && !bad ? 0 : 1) }' "$target" || return 1
    snapshot_sid=$(cut -f1 "$snapshot"); snapshot_dir=$(cut -f2 "$snapshot")
    snapshot_config=$(cut -f3 "$snapshot"); snapshot_launch=$(cut -f4 "$snapshot")
    snapshot_binding=$(cut -f5 "$snapshot")
    record_sid=$(cut -f1 "$target"); record_dir=$(cut -f2 "$target")
    record_config=$(cut -f3 "$target"); record_launch=$(cut -f4 "$target")
    record_binding=$(cut -f5 "$target"); record_name=$(cut -f6 "$target")
    [ "$snapshot_binding" = "$binding" ] \
      && [ "$record_binding" = "$binding" ] \
      && [ "$record_name" = "$name" ] \
      && [ "$snapshot_sid" = "$record_sid" ] \
      && [ "$snapshot_dir" = "$record_dir" ] \
      && [ "$snapshot_config" = "$record_config" ] || return 1
    digest=$("$shasum_bin" -a 256 "$snapshot" 2>/dev/null | awk 'NR == 1 { print $1 }') || return 1
    [[ "$digest" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
    target="$generations/$binding.record-$digest.sid"
    if [ -e "$target" ] || [ -L "$target" ]; then
      [ -f "$target" ] && [ ! -L "$target" ] && cmp -s "$snapshot" "$target" || return 1
    else
      wk_sid_generation_install_file "$generations" "$target" "$snapshot"
      rc=$?
      [ "$rc" -eq 0 ] || return "$rc"
    fi
    WK_SID_ARCHIVE_GENERATION_PATH="$target"
    return 0
  fi
  digest=$("$shasum_bin" -a 256 "$snapshot" 2>/dev/null | awk 'NR == 1 { print $1 }') || return 1
  [[ "$digest" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
  target=$(wk_sid_generation_path "$sid_dir" "$name" "record-$digest") || return 1
  if [ -e "$target" ] || [ -L "$target" ]; then
    [ -f "$target" ] && [ ! -L "$target" ] && cmp -s "$snapshot" "$target" || return 1
  else
    wk_sid_generation_install_file "$generations" "$target" "$snapshot"
    rc=$?
    [ "$rc" -eq 0 ] || return "$rc"
  fi
  WK_SID_ARCHIVE_GENERATION_PATH="$target"
}

# New immutable records are keyed only by the incarnation identifier.  The
# sixth field keeps the display name as searchable metadata for --history;
# it is not part of the pathname and never changes.
wk_sid_binding_create() { # $1=sid dir $2=name $3=binding $4=sid $5=dir $6=config $7=launch
  local sid_dir="$1" name="$2" binding="$3" sid="$4" dir="$5" config="$6" launch="$7"
  local generations target source rc
  wk_sid_name_valid "$name" || return 1
  generations=$(wk_sid_generation_store_prepare "$sid_dir") || return 1
  target=$(wk_sid_binding_path "$sid_dir" "$binding") || return 1
  [ ! -e "$target" ] && [ ! -L "$target" ] || return 2
  umask 077
  source=$(mktemp "$sid_dir/.${name}.binding-record.XXXXXX") || return 1
  if ! printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$sid" "$dir" "$config" "$launch" "$binding" "$name" > "$source" \
    || ! chmod 600 "$source"; then
    rm -f "$source"
    return 1
  fi
  wk_sid_generation_install_file "$generations" "$target" "$source"
  rc=$?
  rm -f "$source"
  return "$rc"
}

wk_sid_binding_matches_current() { # $1=sid dir $2=name $3=binding id
  local sid_dir="$1" name="$2" binding="$3" current record
  local current_sid current_dir current_config current_launch current_binding
  local record_sid record_dir record_config record_launch record_binding record_name
  current="$sid_dir/$name.sid"
  record=$(wk_sid_binding_path "$sid_dir" "$binding") || return 1
  [ -f "$current" ] && [ ! -L "$current" ] \
    && [ -f "$record" ] && [ ! -L "$record" ] || return 1
  awk -F '\t' 'NR == 1 && NF != 5 { bad=1 } NR == 2 && NF != 6 { bad=1 } END { exit(NR == 2 && !bad ? 0 : 1) }' \
    "$current" "$record" || return 1
  current_sid=$(cut -f1 "$current"); current_dir=$(cut -f2 "$current")
  current_config=$(cut -f3 "$current"); current_launch=$(cut -f4 "$current")
  current_binding=$(cut -f5 "$current")
  record_sid=$(cut -f1 "$record"); record_dir=$(cut -f2 "$record")
  record_config=$(cut -f3 "$record"); record_launch=$(cut -f4 "$record")
  record_binding=$(cut -f5 "$record"); record_name=$(cut -f6 "$record")
  [ "$current_binding" = "$binding" ] \
    && [ "$record_binding" = "$binding" ] \
    && [ "$record_name" = "$name" ] \
    && [ "$current_sid" = "$record_sid" ] \
    && [ "$current_dir" = "$record_dir" ] \
    && [ "$current_config" = "$record_config" ]
}

wk_sid_generation_create() { # $1=sid dir $2=name $3=gen $4=sid $5=dir $6=config $7=launch
  local sid_dir="$1" name="$2" generation="$3" sid="$4" dir="$5" config="$6" launch="$7"
  local generations target source rc
  generations=$(wk_sid_generation_store_prepare "$sid_dir") || return 1
  target=$(wk_sid_generation_path "$sid_dir" "$name" "$generation") || return 1
  [ ! -e "$target" ] && [ ! -L "$target" ] || return 2
  umask 077
  source=$(mktemp "$sid_dir/.${name}.generation-record.XXXXXX") || return 1
  if ! printf '%s\t%s\t%s\t%s\n' "$sid" "$dir" "$config" "$launch" > "$source" \
    || ! chmod 600 "$source"; then
    rm -f "$source"
    return 1
  fi
  wk_sid_generation_install_file "$generations" "$target" "$source"
  rc=$?
  rm -f "$source"
  return "$rc"
}

wk_sid_generation_matches_current() { # $1=sid dir $2=name $3=gen
  local sid_dir="$1" name="$2" generation="$3" current generation_file
  local current_sid current_dir current_config current_launch
  local generation_sid generation_dir generation_config generation_launch
  if wk_sid_binding_matches_current "$sid_dir" "$name" "$generation"; then
    return 0
  fi
  current="$sid_dir/$name.sid"
  generation_file=$(wk_sid_generation_path "$sid_dir" "$name" "$generation") || return 1
  [ -f "$current" ] && [ ! -L "$current" ] \
    && [ -f "$generation_file" ] && [ ! -L "$generation_file" ] || return 1
  # A generation is immutable.  The pointer may refresh only its launch
  # metadata after a same-SID resume, so compare the durable binding fields
  # (SID, directory, config root) and deliberately exclude field four.
  awk -F '\t' 'FNR != 1 || NF != 4 { bad=1 } END { exit(NR == 2 && !bad ? 0 : 1) }' \
    "$current" "$generation_file" || return 1
  IFS=$'\t' read -r current_sid current_dir current_config current_launch < "$current"
  IFS=$'\t' read -r generation_sid generation_dir generation_config generation_launch < "$generation_file"
  [ "$current_sid" = "$generation_sid" ] \
    && [ "$current_dir" = "$generation_dir" ] \
    && [ "$current_config" = "$generation_config" ]
}

wk_sid_current_generation() { # $1=sid dir $2=name -> immutable generation for the current durable binding
  local sid_dir="$1" name="$2" file base generation binding fields
  if [ -f "$sid_dir/$name.sid" ] && [ ! -L "$sid_dir/$name.sid" ]; then
    fields=$(awk -F '\t' 'NR == 1 { print NF; exit }' "$sid_dir/$name.sid" 2>/dev/null) || fields=""
    if [ "$fields" = "5" ]; then
      binding=$(cut -f5 "$sid_dir/$name.sid" 2>/dev/null)
      if wk_sid_binding_matches_current "$sid_dir" "$name" "$binding"; then
        printf '%s\n' "$binding"
        return 0
      fi
      return 1
    fi
  fi
  for file in "$sid_dir/generations/$name".*.sid; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    base="${file##*/}"
    generation="${base#"$name".}"
    generation="${generation%.sid}"
    case "$generation" in record-*) continue;; esac
    if wk_sid_generation_matches_current "$sid_dir" "$name" "$generation"; then
      printf '%s\n' "$generation"
      return 0
    fi
  done
  return 1
}

wk_find_named_claude_pid() { # $1=logical name $2=claude executable -> pid
  local name="$1" claude_bin="$2"
  /bin/ps -axo pid=,command= 2>/dev/null | LC_ALL=C awk -v name="$name" -v claude="$claude_bin" '
    $2 == claude {
      for (i=3; i<NF; i++) if ($i == "--name" && $(i+1) == name) { print $1; exit }
    }
  '
}

# stdout is exactly alive/unknown/absent.  A detached Claude whose screen has
# disappeared is unknown, never permission to reuse the logical name.
wk_session_lifecycle_state() { # $1=name $2=claude executable
  local name="$1" claude_bin="$2" session pid
  session=$(wk_resolve_session "$name") || session=""
  if [ -n "$session" ]; then
    printf 'alive\n'
    return 0
  fi
  pid=$(wk_find_named_claude_pid "$name" "$claude_bin") || pid=""
  if [ -n "$pid" ]; then printf 'unknown\n'; else printf 'absent\n'; fi
}

# 同名ファイルへの異SID上書き保護(wk_sid_record_snapshot等)は「別名が既に同じSIDを
# 保持している」ケースを検出しない。--resumeで既存transcriptを新しい名前に束縛する時、
# 旧名の.sidが残っていると二重束縛(2026-09-24、wk-mf/wk-project-accountingが同一SIDを指す
# 事故で発覚)になり得るため、publish直前に他の*.sidを全数走査して検出する。
wk_sid_find_alias() { # $1=sid dir $2=sid $3=exclude name [$4=agent] -> stdout: 同じSIDを持つ他名(1行1件)
  local sid_dir="$1" sid="$2" exclude="$3" agent="${4:-}" f base row other_sid launch config
  [ -n "$sid" ] || return 0
  for f in "$sid_dir"/*.sid; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    base=$(basename "$f" .sid)
    [ "$base" = "$exclude" ] && continue
    row=$(awk 'NR == 1 { print; exit }' "$f" 2>/dev/null) || continue
    other_sid=${row%%$'\t'*}
    # A pending agy row claims the UUID once its launch log and DB agree.
    if [ "$agent" = agy ] && [[ "$other_sid" = pending-* ]] && wk_agy_uuid_valid "$sid"; then
      launch="${other_sid#pending-}"
      config=$(cut -f3 <<< "$row")
      case "$config" in agy|gemini) ;; *) continue;; esac
      [ "$(cut -f4 <<< "$row")" = "$launch" ] || continue
      other_sid=$(wk_agy_observed_sid "$launch" "$config") || continue
    fi
    [ "$other_sid" != "$sid" ] || printf '%s\n' "$base"
  done
}

# sid台帳が無い/失効している時だけ、対象cwdのtranscript本文からagentName/customTitle
# が論理名と一致するものを回収し、wk newと同じ検証順(screen/PID/cwd→JSONL一意性→
# SID重複→世代台帳→原子的公開)で台帳へ登録する。mtimeやopen fdは使わず、一意に
# 確認できなければ記録しない。対象セッションを終了させない(kill操作を含まない)。
# `wk kill`はkill本体の前処理として呼び、`wk sid recover`は単独でこれだけを呼ぶ。
# stdout: 結果を1行。戻り値: 0=回収成功または回収不要(既存台帳が有効) / 1=回収失敗。
wk_sid_recover() { # $1=logical name $2=exact screen id
  if wk_is_agy "$1"; then
    local sid
    if sid=$(wk_agy_resolve_sid "$1"); then
      printf 'agy conversation: %s\n' "$sid"
      return 0
    fi
    printf 'agy %s: 保存済みの会話IDを確認できません\n' "$1"
    return 1
  fi
  local recover_name="$1" recover_screen="$2" recover_sid_dir recover_lock recover_snapshot
  local recover_initial recover_pid recover_cwd recover_open recover_rc recover_sid recover_config
  local recover_aliases recover_backup recover_launch recover_generation recover_generation_path recover_generation_rc recover_root recover_live_sid recover_live_launch
  local -a recover_roots=()
  wk_sid_recover_cleanup() {
    rm -f "${recover_snapshot:-}"
    wk_sid_lock_release "${WK_SID_IDENTITY_LOCK_PATH:-}"
    wk_sid_lock_release "${recover_lock:-}"
    trap - HUP INT QUIT TERM
  }
  recover_sid_dir="$HOME/.local/share/wk-spawn/sid"
  if ! mkdir -p "$recover_sid_dir"; then
    printf 'sid回収失敗（台帳ディレクトリを作成できません）\n'
    return 1
  fi
  if ! wk_sid_lock_acquire "$recover_sid_dir" "$recover_name"; then
    printf 'sid回収失敗（台帳ロックを取得できません）\n'
    return 1
  fi
  recover_lock="$WK_SID_LOCK_PATH"
  recover_snapshot=""
  WK_SID_IDENTITY_LOCK_PATH=""
  trap 'wk_sid_recover_cleanup; exit 1' HUP INT QUIT TERM
  recover_snapshot=$(mktemp "$recover_sid_dir/.${recover_name}.sid.recovery.XXXXXX") || {
    wk_sid_recover_cleanup
    printf 'sid回収失敗（台帳スナップショットを作成できません）\n'
    return 1
  }
  if ! wk_sid_record_snapshot "$recover_sid_dir" "$recover_name" "$recover_snapshot"; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（既存台帳を安全に読めません）\n'
    return 1
  fi
  recover_initial="$WK_SID_RECORD_STATE"
  if [ "$recover_initial" = "present" ]; then
    if ! wk_sid_record_classify "$recover_snapshot"; then
      wk_sid_recover_cleanup
      printf 'sid回収失敗（既存台帳を安全に検証できません）\n'
      return 1
    fi
    if [ "$WK_SID_RECORD_CLASS" = "valid" ]; then
      wk_sid_recover_cleanup
      printf 'sid回収不要（有効な台帳あり: %s）\n' "$WK_SID_OLD_SID"
      return 0
    fi
    if [ "$WK_SID_RECORD_CLASS" = "legacy" ]; then
      wk_sid_recover_cleanup
      printf 'sid回収失敗（既存台帳を安全に検証できません）\n'
      return 1
    fi
  fi
  recover_pid=$(wk_find_claude_pid "${recover_screen%%.*}" "$CLA")
  if [ -z "$recover_pid" ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（screen配下のclaudeプロセスを特定できません）\n'
    return 1
  fi
  recover_cwd=$(wk_pid_cwd "$recover_pid")
  while IFS= read -r recover_root; do
    [ -n "$recover_root" ] && recover_roots+=("$recover_root")
  done < <(wk_known_config_roots)
  recover_open=$(wk_session_jsonl_for_name "$recover_cwd" "$recover_name" "" 0 \
    "${recover_roots[@]+"${recover_roots[@]}"}")
  recover_rc=$?
  if [ "$recover_rc" -ne 0 ]; then
    wk_sid_recover_cleanup
    if [ "$recover_rc" -eq 2 ]; then
      printf 'sid回収失敗（論理名が一致するtranscriptが複数あり一意に特定できません）\n'
    else
      printf 'sid回収失敗（論理名が一致するtranscriptを確認できません）\n'
    fi
    return 1
  fi
  IFS=$'\t' read -r recover_sid recover_config <<< "$recover_open"
  # タイトルが一致するだけの古い会話を掴まない。いまの起動の状態 hook が書いた会話の id と
  # 食い違う時は登録しない。同じ名前の以前の起動が残した状態や、起動を確かめられない状態は
  # いまの会話の証拠にならないので、状態が無い時と同じくタイトルだけで判断する。
  recover_live_launch=$(wk_screen_launch_id "${recover_screen%%.*}")
  recover_live_sid=""
  [ -z "$recover_live_launch" ] || recover_live_sid=$(python3 -c 'import json,sys
try:
    state=json.load(open(sys.argv[1],encoding="utf-8"))
    value=state.get("session_id") if state.get("launch_id")==sys.argv[2] else ""
except (OSError,ValueError,AttributeError): value=""
print(value if isinstance(value,str) else "")' "${WK_STATE_DIR:-$HOME/.local/share/wk-spawn/status}/$recover_name/state.json" "$recover_live_launch" 2>/dev/null) || recover_live_sid=""
  if [ -n "$recover_live_sid" ] && [ "$recover_live_sid" != "$recover_sid" ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（タイトルが一致する会話 %s は、いま開いている会話 %s と異なります）\n' "$recover_sid" "$recover_live_sid"
    return 1
  fi
  if ! wk_sid_identity_lock_acquire "$recover_sid_dir" "$recover_sid"; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（session id台帳ロックを取得できません）\n'
    return 1
  fi
  recover_aliases=$(wk_sid_find_alias "$recover_sid_dir" "$recover_sid" "$recover_name")
  if [ -n "$recover_aliases" ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（idは他名に登録済み: %s）\n' "$(printf '%s' "$recover_aliases" | tr '\n' ' ')"
    return 1
  fi
  # Recovery establishes a durable name -> SID binding just like wk new.
  # Archive an existing stale record before publishing, then create the
  # immutable binding generation.  The mutable pointer is never changed
  # unless both steps complete.
  if ! wk_sid_generation_store_prepare "$recover_sid_dir" >/dev/null; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（世代台帳ディレクトリを安全に作成できません）\n'
    return 1
  fi
  if [ "$recover_initial" = "present" ]; then
    if ! wk_sid_archive_snapshot_generation "$recover_sid_dir" "$recover_name" "$recover_snapshot"; then
      wk_sid_recover_cleanup
      printf 'sid回収失敗（失効台帳の世代退避を保存できません）\n'
      return 1
    fi
  fi
  if [ "$recover_initial" = "present" ]; then
    recover_backup="$recover_sid_dir/$recover_name.sid.conflict-$(date +%s)-$$"
    if [ -e "$recover_backup" ] || ! cp -p "$recover_snapshot" "$recover_backup"; then
      wk_sid_recover_cleanup
      printf 'sid回収失敗（失効台帳のバックアップを保存できません）\n'
      return 1
    fi
  fi
  recover_launch="recovered-$(date +%s)-$$"
  wk_sid_generation_next_id
  recover_generation="$WK_SID_GENERATION_ID"
  recover_generation_path=$(wk_sid_binding_path "$recover_sid_dir" "$recover_generation") || {
    wk_sid_recover_cleanup
    printf 'sid回収失敗（回収世代名を安全に作成できません）\n'
    return 1
  }
  if [ -e "$recover_generation_path" ] || [ -L "$recover_generation_path" ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（回収世代が既に存在します）\n'
    return 1
  fi
  wk_sid_binding_create "$recover_sid_dir" "$recover_name" "$recover_generation" "$recover_sid" "$recover_cwd" "$recover_config" "$recover_launch"
  recover_generation_rc=$?
  if [ "$recover_generation_rc" -eq 2 ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（回収世代が競合しました。台帳ポインタは未変更です）\n'
    return 1
  elif [ "$recover_generation_rc" -ne 0 ]; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（回収世代を作成できません。台帳ポインタは未変更です）\n'
    return 1
  fi
  if ! wk_sid_publish_atomic "$recover_sid_dir" "$recover_name" "$recover_sid" "$recover_cwd" "$recover_config" "$recover_launch" "$recover_generation"; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（台帳を原子的に更新できません）\n'
    return 1
  fi
  if ! wk_sid_generation_matches_current "$recover_sid_dir" "$recover_name" "$recover_generation"; then
    wk_sid_recover_cleanup
    printf 'sid回収失敗（公開済み台帳ポインタが回収世代と一致しません）\n'
    return 1
  fi
  wk_sid_recover_cleanup
  printf 'sid回収成功: %s\n' "$recover_sid"
  return 0
}

# プロジェクト対応表は ~/.config/sc/projects.conf (無ければ $WK_PROJECTS_CONF) から読む。
# 書式・例は projects.conf.example / README.md 参照。実データはこのリポジトリにはコミットしない。
resolve_dir() { # $1=name $2=explicit-dir(optional) -> 絶対パス
  local n="$1" d="${2:-}"
  if [ -n "$d" ]; then (cd "$d" 2>/dev/null && pwd); return; fi
  # 同一 repo を複数窓で開く連番/バリアント名(project-example2, note3, CAP2, project-m_v7 …)は、
  # 末尾の数字と _v/_/- 接尾辞を剥がした基底名でも解決を試みる。
  # これを怠ると連番名が $PWD(=launcher)にフォールバックし、resume/cmd が誤 dir で失敗する。
  local base="$n"
  while [[ "$base" =~ [0-9]$ ]]; do base="${base%[0-9]}"; done
  base="${base%_v}"; base="${base%_}"; base="${base%-}"

  # xxx-n_yyy 形式（wk-req --suffix由来）は、alias照合の前にまず "-n_yyy" を剥がした
  # 基底名でも解決を試みる。これをしないと "sai_cc" や "demo-1_cc" 全体をaliasと
  # 照合しようとして解決に失敗する。この境界(どこまでがbase、どこからがN_yyyか)は
  # 文字列だけからは一意に決まらない: yyy自体が"-数字_"に似た部分文字列を含む場合
  # (例: --suffix review-2_qa → "base-1_review-2_qa")も、base自体がその形を含む
  # 場合(例: base "project-1_alpha" に --suffix qa → "project-1_alpha-1_qa")も
  # あり得て、1つの正規表現では両方を正しく扱えない(2026-09 Codexレビューで両方向の
  # 誤爆を検出)。そこで文字列上あり得る全ての"-数字_"分割点を候補として列挙し、
  # 実際に既知のalias/dirへ解決できるものを採用する。最も具体的(長い)候補から試す
  # ことで、baseが元々"-数字_"風の部分文字列を含むケースを正しく解決し、それが
  # 実在しない場合にのみ短い候補へフォールバックする(誤った分割が別の実在alias/dirと
  # たまたま衝突しない限り、これで両方向のケースを解決できる)。
  local -a suffix_candidates=()
  local scan="$n" scan_prefix=""
  while [[ "$scan" == *-* ]]; do
    scan_prefix="${scan_prefix}${scan%%-*}-"
    scan="${scan#*-}"
    if [[ "$scan" =~ ^([0-9]+)_ ]]; then
      suffix_candidates=("${scan_prefix%-}" "${suffix_candidates[@]+"${suffix_candidates[@]}"}")
    fi
  done

  local cand
  for cand in "$n" "${suffix_candidates[@]+"${suffix_candidates[@]}"}" "$base"; do
    [ -z "$cand" ] && continue
    if [ -f "$WK_PROJECTS_CONF" ]; then
      local line names dir_field agent_field alias hit=""
      while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|'#'*) continue;; esac
        IFS='|' read -r names dir_field agent_field <<<"$line"
        IFS=',' read -ra alias_arr <<<"$names"
        for alias in "${alias_arr[@]}"; do
          alias="${alias// /}"
          [ "$alias" = "$cand" ] && { hit=1; break; }
        done
        [ -n "$hit" ] && { printf '%s\n' "$dir_field"; return; }
      done < "$WK_PROJECTS_CONF"
    fi
    [ -d "$GH/$cand" ] && ls -1 "$GH" 2>/dev/null | LC_ALL=C grep -F -x -e "$cand" >/dev/null && { echo "$GH/$cand"; return; }
  done
  # projects.conf / $GH 探索のどちらにも当たらない場合の最後の情報源: `wk new` が
  # 起動直後に記録した sid state(~/.local/share/wk-spawn/sid/<name>.sid、2列目がdir)。
  # これにより、projects.conf に未登録の名前(明示dirで起動しただけのセッション)でも
  # 以後の `wk cmd` / `wk restart` がdirを解決できる。
  local sid_dir="$HOME/.local/share/wk-spawn/sid"
  if [ -f "$sid_dir/$n.sid" ] && ls -1 "$sid_dir" 2>/dev/null | LC_ALL=C grep -F -x -e "$n.sid" >/dev/null; then
    local sdir
    sdir=$(cut -f2 "$sid_dir/$n.sid" 2>/dev/null)
    [ -n "$sdir" ] && [ -d "$sdir" ] && { (cd "$sdir" 2>/dev/null && pwd); return; }
  fi
  # 最後の手段: sid台帳もprojects.confも未登録でも、`--name`一致で実際に動いている
  # claudeプロセスが見つかれば、そのプロセスのcwdをlsofで直接引く。spawn直後に
  # sid台帳登録が(負荷等で)間に合わないうちに `wk cmd` が呼ばれるレース
  # (2026-09-30、自動キューでのspawn直後にcomposerへ送れなかった事故の調査で発見)
  # に対する救済で、生きているセッションを"unknown session name"で拒否しない。
  if declare -F wk_find_named_claude_pid >/dev/null 2>&1 && declare -F wk_pid_cwd >/dev/null 2>&1; then
    local live_pid live_dir
    live_pid=$(wk_find_named_claude_pid "$n" "${CLA:-$HOME/.local/bin/claude}") || live_pid=""
    if [ -n "$live_pid" ]; then
      live_dir=$(wk_pid_cwd "$live_pid")
      [ -n "$live_dir" ] && [ -d "$live_dir" ] && { printf '%s\n' "$live_dir"; return; }
    fi
  fi
  printf 'wk: unknown session name: %s (pass an explicit directory, or add it to %s)\n' "$n" "$WK_PROJECTS_CONF" >&2
  return 1
}

# dir候補の照合用に、大小文字・区切り文字・連番バリアントを吸収した文字列を返す。
wk_dir_candidate_normalize() { # $1=value -> normalized value
  local value="${1:-}" before=""
  value="$(printf '%s' "$value" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
  while :; do
    before="$value"
    while [[ "$value" == *[0-9] ]]; do value="${value%?}"; done
    case "$value" in
      *_v) value="${value%_v}" ;;
      *_)  value="${value%_}" ;;
      *-)  value="${value%-}" ;;
      *)   ;;
    esac
    [ "$value" = "$before" ] && break
  done
  value="${value//-/}"
  value="${value//_/}"
  value="${value//[[:space:]]/}"
  printf '%s\n' "$value"
}

wk_scan_trim() { # $1=value -> leading/trailing whitespace removed
  local value="${1:-}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s\n' "$value"
}

wk_scan_lower() { # $1=value -> lowercase value
  printf '%s' "${1:-}" | LC_ALL=C tr '[:upper:]' '[:lower:]'
}

# HOME展開・絶対パス化・末尾slash除去を行う。evalは使わず、HOMEの既知表記だけを扱う。
wk_scan_absolute_path() { # $1=path -> absolute path
  local path home
  path="$(wk_scan_trim "${1:-}")"
  [ -n "$path" ] || return 1
  home="${HOME:-}"

  case "$path" in
    '~')          [ -n "$home" ] || return 1; path="$home" ;;
    '~/'*)        [ -n "$home" ] || return 1; path="$home/${path:2}" ;;
    '$HOME')      [ -n "$home" ] || return 1; path="$home" ;;
    '$HOME/'*)    [ -n "$home" ] || return 1; path="$home/${path:6}" ;;
    '${HOME}')    [ -n "$home" ] || return 1; path="$home" ;;
    '${HOME}/'*)  [ -n "$home" ] || return 1; path="$home/${path:8}" ;;
  esac

  case "$path" in
    /*) ;;
    *) path="$PWD/$path" ;;
  esac
  while [ "$path" != "/" ] && [[ "$path" == */ ]]; do path="${path%/}"; done
  printf '%s\n' "$path"
}

# projects.confとのdir単位の比較に使う物理絶対パスを返す。存在しないパスも、
# HOME展開・絶対パス化・末尾slash除去までは行う。
wk_scan_path_key() { # $1=path -> normalized absolute path
  local path physical
  path="$(wk_scan_absolute_path "${1:-}")" || return 1

  if [ -d "$path" ] && physical="$(cd -P "$path" 2>/dev/null && pwd -P)"; then
    printf '%s\n' "$physical"
  else
    printf '%s\n' "$path"
  fi
}

wk_scan_abbreviation() { # $1=directory basename -> lowercase abbreviation or empty
  local name="${1:-}" token abbreviation="" token_count=0 index
  local IFS='-_'
  local -a tokens=()

  read -r -a tokens <<< "$name"
  for ((index = 0; index < ${#tokens[@]}; index++)); do
    token="${tokens[$index]}"
    [ -n "$token" ] || continue
    abbreviation="$abbreviation${token:0:1}"
    token_count=$((token_count + 1))
  done

  if [ "$token_count" -ge 2 ]; then
    wk_scan_lower "$abbreviation"
  elif [ "$token_count" -eq 1 ] && [ "${#name}" -gt 4 ]; then
    wk_scan_lower "${name:0:3}"
  fi
}

# $GH直下の未登録実ディレクトリを、projects.confへ貼れる行として名前順に返す。
# この候補生成自体は表示専用であり、projects.confへの追記はwk_scan_applyが行う。
wk_scan_candidates() (
  unset GLOBIGNORE 2>/dev/null || true
  shopt -s nullglob
  shopt -u dotglob
  export LC_ALL=C

  local scan_root line trimmed_line names dir_field ignored_fields dir_key alias normalized_alias
  local direct_path direct_key direct_name registered normalized_name lower_name abbreviation
  local alias_names collision
  local index other_index alias_index registered_index candidate_count alias_count registered_count
  local -a alias_arr=() registered_paths=() existing_aliases=()
  local -a candidate_names=() candidate_paths=()
  local -a candidate_lower_names=() candidate_normalized_names=() candidate_abbreviations=()
  local -a abbreviation_collisions=()

  if [ -f "${WK_PROJECTS_CONF:-}" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      trimmed_line="$(wk_scan_trim "$line")"
      case "$trimmed_line" in ''|'#'*) continue;; esac

      IFS='|' read -r names dir_field ignored_fields <<< "$line"
      if dir_key="$(wk_scan_path_key "$dir_field")"; then
        registered_paths+=("$dir_key")
      fi

      alias_arr=()
      IFS=',' read -r -a alias_arr <<< "$names"
      alias_count=${#alias_arr[@]}
      for ((alias_index = 0; alias_index < alias_count; alias_index++)); do
        alias="$(wk_scan_trim "${alias_arr[$alias_index]}")"
        [ -n "$alias" ] || continue
        normalized_alias="$(wk_scan_lower "$alias")"
        existing_aliases+=("$normalized_alias")
      done
    done < "$WK_PROJECTS_CONF"
  fi

  scan_root="$(wk_scan_absolute_path "${GH:-}")" || return 0
  [ -d "$scan_root" ] || return 0
  registered_count=${#registered_paths[@]}

  # C localeのpathname expansion順が、そのままdirectory basenameの名前順になる。
  for direct_path in "$scan_root"/*; do
    [ -d "$direct_path" ] || continue
    direct_name="${direct_path##*/}"
    case "$direct_name" in .*) continue;; esac
    direct_key="$(wk_scan_path_key "$direct_path")" || continue

    registered=""
    for ((registered_index = 0; registered_index < registered_count; registered_index++)); do
      if [ "${registered_paths[$registered_index]}" = "$direct_key" ]; then
        registered=1
        break
      fi
    done
    [ -z "$registered" ] || continue

    candidate_names+=("$direct_name")
    candidate_paths+=("$direct_path")
  done

  candidate_count=${#candidate_names[@]}
  for ((index = 0; index < candidate_count; index++)); do
    direct_name="${candidate_names[$index]}"
    lower_name="$(wk_scan_lower "$direct_name")"
    normalized_name="$(wk_dir_candidate_normalize "$direct_name")"
    [ "$normalized_name" = "$lower_name" ] && normalized_name=""
    abbreviation="$(wk_scan_abbreviation "$direct_name")"

    candidate_lower_names+=("$lower_name")
    candidate_normalized_names+=("$normalized_name")
    candidate_abbreviations+=("$abbreviation")
    abbreviation_collisions+=(0)
  done

  # 略語だけを衝突回避する。他候補同士の略語衝突は両方とも落とすため、
  # candidate_abbreviationsは変更せず別arrayへ判定結果を保持する。
  alias_count=${#existing_aliases[@]}
  for ((index = 0; index < candidate_count; index++)); do
    abbreviation="${candidate_abbreviations[$index]}"
    [ -n "$abbreviation" ] || continue
    collision=""

    if [ "$abbreviation" = "${candidate_lower_names[$index]}" ] || \
       { [ -n "${candidate_normalized_names[$index]}" ] && [ "$abbreviation" = "${candidate_normalized_names[$index]}" ]; }; then
      collision=1
    fi

    if [ -z "$collision" ]; then
      for ((alias_index = 0; alias_index < alias_count; alias_index++)); do
        if [ "${existing_aliases[$alias_index]}" = "$abbreviation" ]; then
          collision=1
          break
        fi
      done
    fi

    if [ -z "$collision" ]; then
      for ((other_index = 0; other_index < candidate_count; other_index++)); do
        [ "$other_index" -ne "$index" ] || continue
        if [ "$abbreviation" = "${candidate_lower_names[$other_index]}" ] || \
           { [ -n "${candidate_normalized_names[$other_index]}" ] && [ "$abbreviation" = "${candidate_normalized_names[$other_index]}" ]; } || \
           { [ -n "${candidate_abbreviations[$other_index]}" ] && [ "$abbreviation" = "${candidate_abbreviations[$other_index]}" ]; }; then
          collision=1
          break
        fi
      done
    fi

    [ -z "$collision" ] || abbreviation_collisions[$index]=1
  done

  for ((index = 0; index < candidate_count; index++)); do
    alias_names="${candidate_names[$index]}"
    normalized_name="${candidate_normalized_names[$index]}"
    abbreviation="${candidate_abbreviations[$index]}"
    [ -z "$normalized_name" ] || alias_names="$alias_names,$normalized_name"
    if [ -n "$abbreviation" ] && [ "${abbreviation_collisions[$index]}" -eq 0 ]; then
      alias_names="$alias_names,$abbreviation"
    fi
    printf '%s|%s\n' "$alias_names" "${candidate_paths[$index]}"
  done
)

wk_scan_append_candidates() { # $1=newline-separated conf rows -> append only
  local candidates="${1:-}" conf_path="${WK_PROJECTS_CONF:-}" conf_dir last_line needs_newline=""
  [ -n "$candidates" ] || return 0
  [ -n "$conf_path" ] || { printf 'wk: WK_PROJECTS_CONF is not set\n' >&2; return 1; }

  case "$conf_path" in
    */*) conf_dir="${conf_path%/*}"; [ -n "$conf_dir" ] || conf_dir="/" ;;
    *) conf_dir="." ;;
  esac
  mkdir -p "$conf_dir" || return 1

  if [ -s "$conf_path" ]; then
    last_line=""
    while IFS= read -r last_line; do last_line=""; done < "$conf_path"
    [ -z "$last_line" ] || needs_newline=1
  fi

  {
    [ -z "$needs_newline" ] || printf '\n'
    printf '%s\n' "$candidates"
  } >> "$conf_path"
}

wk_scan_apply() { # scan current $GH and append candidates; stdout=appended rows
  local candidates
  candidates="$(wk_scan_candidates)" || return 1
  [ -n "$candidates" ] || return 0
  wk_scan_append_candidates "$candidates" || return 1
  printf '%s\n' "$candidates"
}

# archive時に既存セッションへ送る固定依頼文。再開時の引き継ぎに必要な情報だけを、
# ツールを使わず短く返させる。
WK_ARCHIVE_SUMMARY_PROMPT='この会話でこれまで行った作業を、再開時に読む前提で日本語10行以内に要約してください。含める項目: 目的/現在の状態/未完了・次の手順/関連ファイル。ツールは使わず、要約だけを返してください。'

wk_archive_summary_prompt() { # stdout: archive用の固定要約依頼文
  printf '%s\n' "$WK_ARCHIVE_SUMMARY_PROMPT"
}

wk_archive_is_idle() { # $1=mtime epoch $2=now epoch $3=idle days -> 閾値以上なら0
  local mtime="${1:-}" now="${2:-}" days="${3:-7}"
  case "$mtime" in ''|*[!0-9]*) return 2 ;; esac
  case "$now" in ''|*[!0-9]*) return 2 ;; esac
  case "$days" in ''|*[!0-9]*) return 2 ;; esac
  mtime=$((10#$mtime))
  now=$((10#$now))
  days=$((10#$days))
  [ "$mtime" -le "$now" ] || return 1
  [ "$((now - mtime))" -ge "$((days * 86400))" ]
}

wk_archive_summary_unavailable() { # $1=reason -> metadata本文用の1行
  local reason="${1:-unknown error}"
  reason="${reason//$'\r'/ }"
  reason="${reason//$'\n'/ }"
  printf '(summary unavailable: %s)\n' "$reason"
}

wk_archive_write_metadata() { # $1=file $2=name $3=dir $4=sid $5=last ISO $6=archived ISO $7=body [$8=error]
  local archive_file="${1:-}" name="${2:-}" dir="${3:-}" sid="${4:-}"
  local last_active="${5:-}" archived_at="${6:-}" body="${7:-}" error="${8:-}"
  local archive_dir tmp value old_sid
  [ "$#" -ge 7 ] && [ -n "$archive_file" ] || return 2
  for value in "$name" "$dir" "$sid" "$last_active" "$archived_at"; do
    case "$value" in *$'\n'*|*$'\r'*) return 2 ;; esac
  done
  [ -z "$error" ] || body="$(wk_archive_summary_unavailable "$error")"

  case "$archive_file" in
    */*) archive_dir="${archive_file%/*}"; [ -n "$archive_dir" ] || archive_dir="/" ;;
    *) archive_dir="." ;;
  esac
  mkdir -p "$archive_dir" || return 1
  # 同じ名前を別の会話に使い回した時、前の会話の要約を上書きで失わない。
  if old_sid=$(wk_archive_read_metadata "$archive_file" sid) && [ "$old_sid" != "$sid" ]; then
    case "$old_sid" in ''|*[!A-Za-z0-9_-]*) old_sid=unknown ;; esac
    mkdir -p "$archive_dir/previous" \
      && cp -p "$archive_file" "$archive_dir/previous/$name-$old_sid.md" || return 1
  fi
  tmp="${archive_file}.tmp.$$"
  (
    umask 077
    {
      printf 'name: %s\n' "$name"
      printf 'dir: %s\n' "$dir"
      printf 'sid: %s\n' "$sid"
      printf 'last_active: %s\n' "$last_active"
      printf 'archived_at: %s\n' "$archived_at"
      printf '%s\n' '---'
      printf '%s\n' "$body"
    } > "$tmp"
  ) || { rm -f "$tmp"; return 1; }
  mv -f "$tmp" "$archive_file" || { rm -f "$tmp"; return 1; }
}

wk_archive_read_metadata() { # $1=file $2=name|dir|sid|last_active|archived_at|summary
  local archive_file="${1:-}" field="${2:-}"
  [ -f "$archive_file" ] || return 1
  case "$field" in
    name|dir|sid|last_active|archived_at)
      awk -v prefix="$field: " '
        $0 == "---" { exit }
        index($0, prefix) == 1 { print substr($0, length(prefix) + 1); found=1; exit }
        END { if (!found) exit 1 }
      ' "$archive_file"
      ;;
    summary)
      awk '
        $0 == "---" {
          if ((getline line) > 0) { print line; found=1 }
          exit
        }
        END { if (!found) exit 1 }
      ' "$archive_file"
      ;;
    *) return 2 ;;
  esac
}

wk_dir_candidate_levenshtein() { # $1=left $2=right -> edit distance
  local left="${1:-}" right="${2:-}" left_len right_len i j cost
  local deletion insertion substitution minimum left_char right_char
  local -a previous=() current=()

  left_len=${#left}
  right_len=${#right}
  for ((j = 0; j <= right_len; j++)); do previous[$j]=$j; done
  for ((i = 1; i <= left_len; i++)); do
    current=()
    current[0]=$i
    left_char="${left:$((i - 1)):1}"
    for ((j = 1; j <= right_len; j++)); do
      right_char="${right:$((j - 1)):1}"
      if [ "$left_char" = "$right_char" ]; then cost=0; else cost=1; fi
      deletion=$((previous[$j] + 1))
      insertion=$((current[$((j - 1))] + 1))
      substitution=$((previous[$((j - 1))] + cost))
      minimum=$deletion
      [ "$insertion" -lt "$minimum" ] && minimum=$insertion
      [ "$substitution" -lt "$minimum" ] && minimum=$substitution
      current[$j]=$minimum
    done
    previous=("${current[@]}")
  done
  printf '%s\n' "${previous[$right_len]}"
}

wk_dir_candidate_has_token() { # $1=normalized query $2=raw alias/dir basename
  local query="$1" raw_candidate="$2" token normalized_token
  local IFS='-_'
  local -a tokens=()

  read -r -a tokens <<< "$raw_candidate"
  for token in "${tokens[@]}"; do
    normalized_token="$(wk_dir_candidate_normalize "$token")"
    [ -n "$normalized_token" ] && [ "$normalized_token" = "$query" ] && return 0
  done
  return 1
}

wk_dir_candidate_score() { # $1=normalized query $2=raw alias/dir basename -> 0..500
  local query="$1" raw_candidate="$2" candidate distance token normalized_token
  local IFS='-_'
  local -a tokens=()
  candidate="$(wk_dir_candidate_normalize "$raw_candidate")"
  [ -n "$query" ] && [ -n "$candidate" ] || { printf '0\n'; return; }

  if [ "$candidate" = "$query" ]; then
    printf '500\n'
  # 1〜2文字の別名は完全一致以外では候補を広げすぎるため、曖昧照合の対象外にする。
  elif [ "${#query}" -ge 3 ] && [ "${#candidate}" -ge 3 ] && [[ "$candidate" == "$query"* || "$query" == "$candidate"* ]]; then
    printf '400\n'
  elif [ "${#query}" -ge 3 ] && [ "${#candidate}" -ge 3 ] && [[ "$candidate" == *"$query"* || "$query" == *"$candidate"* ]]; then
    printf '300\n'
  elif wk_dir_candidate_has_token "$query" "$raw_candidate"; then
    printf '200\n'
  # 3文字以下の問い合わせは d<=2 だと無関係な候補まで拾うため、綴り揺れ照合の対象外にする。
  elif [ "${#query}" -gt 3 ]; then
    if [ "${#candidate}" -ge 3 ]; then
      distance="$(wk_dir_candidate_levenshtein "$query" "$candidate")"
      [ "$distance" -le 2 ] && { printf '100\n'; return; }
    fi
    read -r -a tokens <<< "$raw_candidate"
    for token in "${tokens[@]}"; do
      normalized_token="$(wk_dir_candidate_normalize "$token")"
      [ "${#normalized_token}" -ge 3 ] || continue
      distance="$(wk_dir_candidate_levenshtein "$query" "$normalized_token")"
      [ "$distance" -le 2 ] && { printf '100\n'; return; }
    done
    printf '0\n'
  else
    printf '0\n'
  fi
}

# dir解決失敗時に、正規化スコア順の候補を最大5件、既存呼び出し互換のカンマ区切りで返す。
dir_candidates_hint() ( # $1=name -> "dirname [alias, ...], ..." / 候補なしなら空行
  # この関数は表示専用。収集した候補で projects.conf を変更したり自動起動したりしない。
  shopt -s nullglob dotglob
  export LC_ALL=C

  local query="$(wk_dir_candidate_normalize "${1:-}")"
  [ -n "$query" ] || { printf '\n'; return 0; }

  local line="" trimmed_line="" names="" dir_field="" ignored_fields="" dir_key="" dir_base=""
  local alias="" existing_alias="" direct_path="" source_root="" home_workspace="" score="" best_score=""
  local display="" representative="" representative_normalized="" other_aliases="" normalized_alias="" output=""
  local candidate_sort_name="" best_sort_name="" candidate_sort_path="" best_sort_path=""
  local duplicate="" choose="" collision_count=""
  local candidate_index=0 index=0 selected_index=0 best_index=0 rank=0 config_order=0
  local -a alias_arr=() candidate_keys=() candidate_paths=() candidate_bases=()
  local -a candidate_alias_lists=() candidate_conf_orders=() candidate_tie_groups=() candidate_scores=() selected=()

  # projects.conf はdir_field（末尾スラッシュを除く）をキーに集約し、全行のaliasを掲載順で保持する。
  if [ -f "${WK_PROJECTS_CONF:-}" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      trimmed_line="${line#"${line%%[![:space:]]*}"}"
      case "$trimmed_line" in ''|'#'*) continue;; esac
      config_order=$((config_order + 1))

      IFS='|' read -r names dir_field ignored_fields <<< "$line"
      dir_field="${dir_field#"${dir_field%%[![:space:]]*}"}"
      dir_field="${dir_field%"${dir_field##*[![:space:]]}"}"
      dir_key="$dir_field"
      while [ "$dir_key" != "/" ] && [[ "$dir_key" == */ ]]; do dir_key="${dir_key%/}"; done
      if [ -n "$dir_key" ]; then
        dir_base="${dir_key##*/}"
      else
        dir_base=""
        dir_key="__wk_empty_config_dir_${config_order}"
      fi
      if [ -z "$dir_base" ] && [ "$dir_key" = "/" ]; then dir_base="/"; fi

      candidate_index=-1
      for ((index = 0; index < ${#candidate_keys[@]}; index++)); do
        [ "${candidate_keys[$index]}" = "$dir_key" ] && { candidate_index=$index; break; }
      done
      if [ "$candidate_index" -lt 0 ]; then
        candidate_index=${#candidate_keys[@]}
        candidate_keys+=("$dir_key")
        candidate_paths+=("$dir_key")
        candidate_bases+=("$dir_base")
        candidate_alias_lists+=("")
        candidate_conf_orders+=("$config_order")
        candidate_tie_groups+=(0)
      fi

      IFS=',' read -r -a alias_arr <<< "$names"
      for ((index = 0; index < ${#alias_arr[@]}; index++)); do
        alias="${alias_arr[$index]}"
        alias="${alias#"${alias%%[![:space:]]*}"}"
        alias="${alias%"${alias##*[![:space:]]}"}"
        [ -n "$alias" ] || continue
        duplicate=""
        while IFS= read -r existing_alias; do
          [ "$existing_alias" = "$alias" ] && { duplicate=1; break; }
        done <<< "${candidate_alias_lists[$candidate_index]}"
        [ -z "$duplicate" ] || continue
        if [ -n "${candidate_alias_lists[$candidate_index]}" ]; then
          candidate_alias_lists[$candidate_index]="${candidate_alias_lists[$candidate_index]}"$'\n'"$alias"
        else
          candidate_alias_lists[$candidate_index]="$alias"
        fi
      done
    done < "$WK_PROJECTS_CONF"
  fi

  # 未登録dirも、$GH と $HOME/workspace の直下から候補に加える。前者と同じフルパスは集約する。
  home_workspace="${HOME:-}"
  [ -z "$home_workspace" ] || home_workspace="$home_workspace/workspace"
  for source_root in "${GH:-}" "$home_workspace"; do
    [ -n "$source_root" ] && [ -d "$source_root" ] || continue
    for direct_path in "$source_root"/*; do
      [ -d "$direct_path" ] || continue
      dir_key="${direct_path%/}"
      dir_base="${dir_key##*/}"
      candidate_index=-1
      for ((index = 0; index < ${#candidate_keys[@]}; index++)); do
        [ "${candidate_keys[$index]}" = "$dir_key" ] && { candidate_index=$index; break; }
      done
      [ "$candidate_index" -lt 0 ] || continue
      candidate_keys+=("$dir_key")
      candidate_paths+=("$dir_key")
      candidate_bases+=("$dir_base")
      candidate_alias_lists+=("")
      candidate_conf_orders+=(0)
      candidate_tie_groups+=(1)
    done
  done

  # aliasとdir basenameのどちらかで得た最高スコアを、そのdirのスコアとして採用する。
  for ((candidate_index = 0; candidate_index < ${#candidate_keys[@]}; candidate_index++)); do
    best_score=0
    while IFS= read -r alias; do
      [ -n "$alias" ] || continue
      score="$(wk_dir_candidate_score "$query" "$alias")"
      [ "$score" -le "$best_score" ] || best_score=$score
    done <<< "${candidate_alias_lists[$candidate_index]}"
    if [ -n "${candidate_bases[$candidate_index]}" ]; then
      score="$(wk_dir_candidate_score "$query" "${candidate_bases[$candidate_index]}")"
      [ "$score" -le "$best_score" ] || best_score=$score
    fi
    candidate_scores[$candidate_index]=$best_score
  done

  # score降順。同点はprojects.conf掲載順、その後はdir名・フルパスの昇順で安定させる。
  for ((rank = 0; rank < 5; rank++)); do
    best_index=-1
    for ((candidate_index = 0; candidate_index < ${#candidate_keys[@]}; candidate_index++)); do
      [ "${candidate_scores[$candidate_index]}" -gt 0 ] || continue
      duplicate=""
      if [ "${#selected[@]}" -gt 0 ]; then
        for selected_index in "${selected[@]}"; do
          [ "$selected_index" -eq "$candidate_index" ] && { duplicate=1; break; }
        done
      fi
      [ -z "$duplicate" ] || continue

      choose=""
      if [ "$best_index" -lt 0 ] || [ "${candidate_scores[$candidate_index]}" -gt "${candidate_scores[$best_index]}" ]; then
        choose=1
      elif [ "${candidate_scores[$candidate_index]}" -eq "${candidate_scores[$best_index]}" ]; then
        if [ "${candidate_tie_groups[$candidate_index]}" -lt "${candidate_tie_groups[$best_index]}" ]; then
          choose=1
        elif [ "${candidate_tie_groups[$candidate_index]}" -eq "${candidate_tie_groups[$best_index]}" ]; then
          if [ "${candidate_tie_groups[$candidate_index]}" -eq 0 ] && [ "${candidate_conf_orders[$candidate_index]}" -lt "${candidate_conf_orders[$best_index]}" ]; then
            choose=1
          elif [ "${candidate_tie_groups[$candidate_index]}" -ne 0 ] || [ "${candidate_conf_orders[$candidate_index]}" -eq "${candidate_conf_orders[$best_index]}" ]; then
            candidate_sort_name="${candidate_bases[$candidate_index]:-${candidate_paths[$candidate_index]}}"
            best_sort_name="${candidate_bases[$best_index]:-${candidate_paths[$best_index]}}"
            candidate_sort_path="${candidate_paths[$candidate_index]}"
            best_sort_path="${candidate_paths[$best_index]}"
            if [[ "$candidate_sort_name" < "$best_sort_name" ]] || { [ "$candidate_sort_name" = "$best_sort_name" ] && [[ "$candidate_sort_path" < "$best_sort_path" ]]; }; then
              choose=1
            fi
          fi
        fi
      fi
      [ -z "$choose" ] || best_index=$candidate_index
    done
    [ "$best_index" -ge 0 ] || break
    selected+=("$best_index")

    representative="${candidate_bases[$best_index]}"
    if [ -z "$representative" ]; then
      while IFS= read -r alias; do
        [ -n "$alias" ] && { representative=$alias; break; }
      done <<< "${candidate_alias_lists[$best_index]}"
    fi
    [ -n "$representative" ] || representative="${candidate_paths[$best_index]}"

    collision_count=0
    for ((index = 0; index < ${#candidate_keys[@]}; index++)); do
      [ "${candidate_bases[$index]}" = "${candidate_bases[$best_index]}" ] && collision_count=$((collision_count + 1))
    done
    display="$representative"
    [ "$collision_count" -le 1 ] || display="$display (${candidate_paths[$best_index]})"

    representative_normalized="$(wk_dir_candidate_normalize "$representative")"
    other_aliases=""
    while IFS= read -r alias; do
      [ -n "$alias" ] || continue
      normalized_alias="$(wk_dir_candidate_normalize "$alias")"
      [ "$normalized_alias" = "$representative_normalized" ] && continue
      if [ -n "$other_aliases" ]; then other_aliases+=", "; fi
      other_aliases+="$alias"
    done <<< "${candidate_alias_lists[$best_index]}"
    [ -z "$other_aliases" ] || display="$display [$other_aliases]"

    if [ -n "${output:-}" ]; then output+=", "; else output=""; fi
    output+="$display"
  done
  printf '%s\n' "${output:-}"
)

wk_direct_child_pids() { # $1=parent pid -> child pids, one per line
  "${WK_VERIFY_PS:-/bin/ps}" -axo pid=,ppid= 2>/dev/null | awk -v parent="$1" '$2 == parent { print $1 }'
}

# screen の親プロセス自体は起動コマンド文字列に claude を含むため候補にしない。
# 子孫だけを辿り、argv の先頭が実際に起動した $CLA と一致するものを採用する。
wk_find_claude_pid() { # $1=screen root pid $2=claude executable -> pid
  local root="$1" claude_bin="$2" current child command
  local -a queue=("$root")
  local index=0
  while [ "$index" -lt "${#queue[@]}" ]; do
    current="${queue[$index]}"
    index=$((index + 1))
    while IFS= read -r child; do
      [ -n "$child" ] || continue
      command=$("${WK_VERIFY_PS:-/bin/ps}" -ww -p "$child" -o command= 2>/dev/null)
      case "$command" in
        "$claude_bin"|"$claude_bin "*) printf '%s\n' "$child"; return 0 ;;
      esac
      queue+=("$child")
    done < <(wk_direct_child_pids "$current")
  done
  return 1
}

# sc new は WK_LAUNCH_ID を起動コマンドの文字列で渡し、screen server の引数にそのまま残る。
wk_screen_launch_id() { # $1=screen server pid -> その窓の起動 id(状態 hook なしの起動・確認不能なら空)
  "${WK_VERIFY_PS:-/bin/ps}" -ww -p "$1" -o command= 2>/dev/null \
    | LC_ALL=C sed -nE 's/^.* exec env .* WK_LAUNCH_ID=([0-9]+-[0-9]+-[0-9]+) .*$/\1/p' | head -n 1
}

wk_pid_cwd() { # $1=pid -> cwd path
  local lsof_bin="${WK_LSOF_BIN:-/usr/sbin/lsof}"
  "$lsof_bin" -a -p "$1" -d cwd -Fn 2>/dev/null | awk '/^n/ { sub(/^n/, ""); print; exit }'
}

# Claude Codeは絶対pathをprojects/配下のproject key(dir名)化する時、"/"だけでなく
# 英数字以外の文字を1文字ごとに"-"へ置換する(連続する特殊文字も畳み込まれず
# 1文字ずつ"-"になる)。2026-10-05、ホームディレクトリ名に"."を含むこの環境で
# 一時dirに"." "_"を混在させたcwdで`claude -p`を実際に実行し、生成された
# projects/配下のdir名を直接確認して特定した("." "_"いずれも単独で"-"に変換され、
# 連続する"a..b__c"は"a--b--c"になった。元のwk実装は"/"だけを置換していたため、
# "."を含む絶対path配下の既存transcriptを一切見つけられず、`wk new`の新規sid検出
# ・`wk restart`の既存sid検証・`wk sessions`・`wk cmd`の送達確認スナップショット等
# 複数箇所が同時に影響を受けていた)。全呼び出し元はこの1箇所だけを経由させ、
# 同じ誤り(置換対象文字集合の取り違え)が複数箇所に分散して再発することを防ぐ。
wk_encode_project_key() { # $1=絶対path -> Claude Codeのprojects/配下project key
  local path="$1" out="" len i c
  len=${#path}
  for ((i = 0; i < len; i++)); do
    c="${path:i:1}"
    case "$c" in
      [A-Za-z0-9]) out+="$c" ;;
      *) out+="-" ;;
    esac
  done
  printf '%s\n' "$out"
}

# stdout: "config-dir<TAB>jsonl-path" for every transcript candidate below the
# exact project directory for cwd.  Both macOS /private/{tmp,var} spellings are
# included because Claude may derive its project key from the physical cwd.
wk_session_jsonl_candidate_records() { # $1=cwd $2...=config roots
  local cwd="$1" root enc path config existing duplicate
  local -a roots=() encodings=() paths=()
  shift
  roots=("$@")
  [ -n "$cwd" ] && [ "${#roots[@]}" -gt 0 ] || return 1
  case "$cwd" in /*) ;; *) return 1;; esac
  enc=$(wk_encode_project_key "$cwd")
  encodings+=("$enc")
  case "$cwd" in /private/*)
    enc=$(wk_encode_project_key "${cwd#/private}")
    encodings+=("$enc")
    ;;
  /tmp/*|/var/*)
    enc=$(wk_encode_project_key "/private$cwd")
    encodings+=("$enc")
    ;;
  esac
  for root in "${roots[@]}"; do
    case "$root" in ''|*$'\n'*|*$'\r'*|*$'\t'*) continue;; esac
    config="$root"
    [ ! -d "$HOME/.claude" ] || [ ! "$root" -ef "$HOME/.claude" ] || config="-"
    for enc in "${encodings[@]}"; do
      for path in "$root/projects/$enc/"*.jsonl; do
        [ -f "$path" ] || continue
        case "$path" in *$'\n'*|*$'\r'*|*$'\t'*) continue;; esac
        duplicate=""
        for existing in "${paths[@]+"${paths[@]}"}"; do
          [ "$path" -ef "$existing" ] && { duplicate=1; break; }
        done
        [ -n "$duplicate" ] && continue
        paths+=("$path")
        printf '%s\t%s\n' "$config" "$path"
      done
    done
  done
}

# stdout: "session-id<TAB>config-dir" for the one candidate whose first 20
# JSONL records identify the expected logical name.  A candidate matches only
# through custom-title.customTitle or agent-name.agentName; open file
# descriptors and mtimes are deliberately not identity evidence.
wk_session_jsonl_for_name() { # $1=cwd $2=name $3=pre-launch paths $4=only-new(0/1) $5...=config roots
  local cwd="$1" name="$2" pre="$3" only_new="$4" config path
  local -a candidate_args=()
  shift 4
  [ -n "$cwd" ] && [ -n "$name" ] && [ "$#" -gt 0 ] || return 1
  while IFS=$'\t' read -r config path; do
    [ -n "$config" ] && [ -n "$path" ] || continue
    candidate_args+=("$config" "$path")
  done < <(wk_session_jsonl_candidate_records "$cwd" "$@")
  python3 - "$name" "$pre" "$only_new" "${candidate_args[@]+"${candidate_args[@]}"}" <<'PY'
import json
import os
import re
import sys

name, pre_raw, only_new = sys.argv[1:4]
args = sys.argv[4:]
if only_new not in {"0", "1"} or len(args) % 2:
    raise SystemExit(1)
preexisting = set(pre_raw.splitlines()) if only_new == "1" else set()
uuid_re = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
matches = []

for config, path in zip(args[0::2], args[1::2]):
    if path in preexisting:
        continue
    base = os.path.basename(path)
    if not base.endswith(".jsonl"):
        continue
    sid = base[:-6]
    if not uuid_re.fullmatch(sid):
        continue
    matched = False
    try:
        with open(path, encoding="utf-8", errors="replace") as transcript:
            for _, line in zip(range(20), transcript):
                try:
                    record = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if (record.get("type") == "agent-name" and record.get("agentName") == name) or (
                    record.get("type") == "custom-title" and record.get("customTitle") == name
                ):
                    matched = True
                    break
    except OSError:
        continue
    if matched:
        matches.append((sid, config))

matches = list(dict.fromkeys(matches))
if len(matches) != 1:
    raise SystemExit(1 if not matches else 2)
print(f"{matches[0][0]}\t{matches[0][1]}")
PY
}

# Main account plus every explicitly configured account root.  Used only when
# kill must recover a missing/invalid SID record and therefore has no trusted
# config-root field to start from.
wk_known_config_roots() {
  local line names dir_field agent_field config_field allowed_field root existing duplicate
  local -a roots=("$HOME/.claude")
  if [ -f "${WK_PROJECTS_CONF:-}" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in ''|'#'*) continue;; esac
      IFS='|' read -r names dir_field agent_field config_field allowed_field <<< "$line"
      root=$(wk_scan_absolute_path "$config_field" 2>/dev/null) || continue
      duplicate=""
      for existing in "${roots[@]}"; do
        if [ -d "$root" ] && [ -d "$existing" ]; then
          [ "$root" -ef "$existing" ] && { duplicate=1; break; }
        else
          [ "$root" = "$existing" ] && { duplicate=1; break; }
        fi
      done
      [ -n "$duplicate" ] || roots+=("$root")
    done < "$WK_PROJECTS_CONF"
  fi
  printf '%s\n' "${roots[@]}"
}

# Poll for both facts that make launch completion meaningful: the exact current
# wk screen window exists, and its own Claude child is in the expected cwd.
# On return, WK_LAUNCH_PID or WK_LAUNCH_VERIFY_REASON is set; nothing is printed.
wk_wait_for_launch() { # $1=name $2=expected dir [$3=timeout] [$4=interval] [$5=agent]
  local name="$1" dir="$2"
  local timeout="${3:-${WK_LAUNCH_TIMEOUT_SEC:-30}}"
  local interval="${4:-${WK_LAUNCH_POLL_INTERVAL_SEC:-0.25}}"
  local expected deadline now session_id root pid cwd last_reason="screen窓なし"
  local agent="${5:-claude}" executable="$CLA" label=claude
  if [ "$agent" = agy ]; then
    executable=$(wk_agy_bin) || {
      WK_LAUNCH_PID=""
      WK_LAUNCH_VERIFY_REASON="agy binary not found"
      return 1
    }
    label=agy
  fi

  case "$timeout" in ''|*[!0-9]*) timeout=30;; esac
  expected=$(cd "$dir" 2>/dev/null && pwd -P) || {
    WK_LAUNCH_PID=""
    WK_LAUNCH_VERIFY_REASON="期待dirに移動できません"
    return 1
  }
  deadline=$(( $(date +%s) + timeout ))
  WK_LAUNCH_PID=""
  WK_LAUNCH_VERIFY_REASON=""

  while :; do
    pid=""
    cwd=""
    session_id=$(wk_current_session_id "$name")
    if [ -z "$session_id" ]; then
      last_reason="screen窓なし"
    else
      root="${session_id%%.*}"
      pid=$(wk_find_claude_pid "$root" "$executable")
      if [ -z "$pid" ]; then
        last_reason="${label}プロセスなし"
      else
        cwd=$(wk_pid_cwd "$pid")
        if [ -z "$cwd" ]; then
          last_reason="cwd取得不可"
        elif [ "$cwd" -ef "$expected" ]; then
          WK_LAUNCH_PID="$pid"
          wk_launch_diag_mark wait "OK session=$session_id pid=$pid cwd=$cwd"
          return 0
        else
          last_reason="cwd不一致"
        fi
      fi
    fi
    # 判定のたびに追記する(最後の1回だけでなく、30秒間の推移を後から追えるように)。
    wk_launch_diag_mark wait "$last_reason session=${session_id:--} pid=${pid:--} cwd=${cwd:--}"

    now=$(date +%s)
    if [ "$now" -ge "$deadline" ]; then
      WK_LAUNCH_VERIFY_REASON="タイムアウト: $last_reason"
      return 1
    fi
    sleep "$interval"
  done
}

# --- 一時領域とスクラッチ ------------------------------------------------------
# 一時ファイルはすべて、どのセッションの持ち物かがパスから分かる
# /private/tmp/claude-<uid>/ (WK_CLAUDE_TMP_ROOT で差し替え可) 配下に置く。
# - Claude 子セッション: Claude Code 既定の scratchpad
#   (<root>/<project>/<session-uuid>/scratchpad)をそのまま使わせ、wk は場所を渡さない。
# - Codex 子セッション: wk_scratch.py が <root>/<project>/<wk名>/scratchpad を作る。
# - wk 自身: 呼び出し元 Claude セッションの scratchpad/wk、無ければ <root>/wk。
# 値は呼び出し時に評価する(sc.conf は wk-common.sh の後で読まれるため)。
wk_spawn_base() { printf '%s\n' "${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}"; }

# --- 起動診断(launch diagnostics) ----------------------------------------------
# `wk new` 1回ごとに <spawn base>/launch/<name>/<UTC時刻>-<launch id>/ を作り、後から
# 起動失敗(タイムアウト: screen窓なし 等)や長時間戻らない原因を追えるようにする。
#   meta.txt              起動要求の概要(名前・dir・wk の pid・開始時刻)
#   request_id            wk-spawner 経由の時だけ、依頼 id(wk-req の待ち切れ報告と突き合わせる)
#   cmd.txt               起動コマンド。環境変数は名前のみ(値は書かない)
#   screen.stderr         `screen -dmS` 自体の stderr(従来は /dev/null に捨てていた)
#   claude.stderr         claude の stderr の写し(端末にも従来どおり表示される)
#   timeline.log          各段階と、起動待ちの判定(時刻・理由)を毎回追記
#   screen-ls.txt ps.txt state.txt claude-stderr-tail.txt
#                         起動待ちタイムアウト時点のスナップショット
#   result                最終結果(OK pid=... / FAIL ...)
# 秘密情報は書かない: 環境変数は名前だけ、ps の NAME=value は値を伏せる。
# WK_LAUNCH_DIAG=0 で無効化(従来どおり screen の stderr は /dev/null)。
# 古いフォルダは WK_LAUNCH_DIAG_KEEP_DAYS(既定14日) と
# WK_LAUNCH_DIAG_KEEP_PER_NAME(既定50件/名前) で自動削除する。
wk_launch_diag_root() { printf '%s\n' "${WK_LAUNCH_DIAG_DIR:-$(wk_spawn_base)/launch}"; }

wk_launch_diag_now() { date -u '+%Y-%m-%dT%H:%M:%SZ'; }

# NAME=value の value を伏せる(ps のコマンド行や起動コマンドを残す時用)。
wk_launch_diag_redact() {
  sed -E "s/([A-Za-z_][A-Za-z0-9_]*)=('[^']*'|\"[^\"]*\"|[^[:space:]]*)/\\1=<redacted>/g"
}

wk_launch_diag_prune() { # $1=<root>/<name>; 期限切れと件数超過の診断フォルダを消す
  local base="$1" keep_days keep_n entry excess i=0
  local -a entries=()
  [ -d "$base" ] || return 0
  keep_days="${WK_LAUNCH_DIAG_KEEP_DAYS:-14}"
  case "$keep_days" in ''|*[!0-9]*) keep_days=14;; esac
  keep_n="${WK_LAUNCH_DIAG_KEEP_PER_NAME:-50}"
  case "$keep_n" in ''|*[!0-9]*) keep_n=50;; esac
  [ "$keep_n" -ge 1 ] || keep_n=1
  # 診断フォルダの名前(<YYYYmmddTHHMMSSZ>-<id>)に一致するものだけを対象にする。
  find "$base" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*T[0-9]*Z-*' \
    -mtime +"$keep_days" -exec rm -rf {} + 2>/dev/null
  for entry in "$base"/[0-9]*T[0-9]*Z-*; do
    [ -d "$entry" ] && [ ! -L "$entry" ] && entries+=("$entry")
  done
  # 名前は UTC 時刻で始まるので、グロブの辞書順がそのまま古い順になる。
  excess=$(( ${#entries[@]} - keep_n ))
  while [ "$i" -lt "$excess" ]; do
    rm -rf "${entries[$i]}"
    i=$((i + 1))
  done
  return 0
}

# 診断フォルダを作り WK_LAUNCH_DIAG_PATH に入れる。作れない/無効なら空のまま
# (診断の失敗で起動そのものは止めない)。
wk_launch_diag_begin() { # $1=name $2=launch id
  local name="$1" id="$2" root base path
  WK_LAUNCH_DIAG_PATH=""
  [ "${WK_LAUNCH_DIAG:-1}" != "0" ] || return 0
  wk_sid_name_valid "$name" || return 0
  case "$id" in ''|*[!A-Za-z0-9_-]*) return 0;; esac
  root=$(wk_launch_diag_root)
  base="$root/$name"
  path="$base/$(date -u '+%Y%m%dT%H%M%SZ')-$id"
  ( umask 077; mkdir -p "$path" ) 2>/dev/null || return 0
  WK_LAUNCH_DIAG_PATH="$path"
  {
    printf 'name: %s\n' "$name"
    printf 'started: %s\n' "$(wk_launch_diag_now)"
    printf 'launch_id: %s\n' "$id"
    printf 'wk_pid: %s\n' "$$"
  } > "$path/meta.txt" 2>/dev/null || true
  case "${WK_SPAWN_REQUEST_ID:-}" in
    ''|*[!A-Za-z0-9_-]*) ;;
    *) printf '%s\n' "$WK_SPAWN_REQUEST_ID" > "$path/request_id" 2>/dev/null || true ;;
  esac
  wk_launch_diag_prune "$base"
  return 0
}

wk_launch_diag_mark() { # $1=kind $2...=detail -> timeline.log に1行追記
  [ -n "${WK_LAUNCH_DIAG_PATH:-}" ] || return 0
  local kind="$1"
  shift
  printf '%s\t%s\t%s\n' "$(wk_launch_diag_now)" "$kind" "$*" \
    >> "$WK_LAUNCH_DIAG_PATH/timeline.log" 2>/dev/null || true
}

wk_launch_diag_meta() { # $1=key $2=value -> meta.txt に追記
  [ -n "${WK_LAUNCH_DIAG_PATH:-}" ] || return 0
  printf '%s: %s\n' "$1" "$2" >> "$WK_LAUNCH_DIAG_PATH/meta.txt" 2>/dev/null || true
}

wk_launch_diag_result() { # $1=結果1行
  [ -n "${WK_LAUNCH_DIAG_PATH:-}" ] || return 0
  printf '%s\t%s\n' "$1" "$(wk_launch_diag_now)" > "$WK_LAUNCH_DIAG_PATH/result" 2>/dev/null || true
  wk_launch_diag_mark result "$1"
}

# 起動コマンドの記録。値を含み得る環境変数は名前だけを書く。
wk_launch_diag_write_cmd() { # $1=dir $2=screen session $3=env prefix(env -u ... NAME=value ...) $4=claude args(表示用)
  [ -n "${WK_LAUNCH_DIAG_PATH:-}" ] || return 0
  local unset_names set_names
  unset_names=$(printf '%s\n' "$3" | grep -oE -- '-u [A-Za-z_][A-Za-z0-9_]*' | sed 's/^-u //' | tr '\n' ' ')
  set_names=$(printf '%s\n' "$3" | grep -oE '(^|[[:space:]])[A-Za-z_][A-Za-z0-9_]*=' | sed -E 's/^[[:space:]]+//; s/=$//' | tr '\n' ' ')
  {
    printf 'cwd: %s\n' "$1"
    printf 'screen: %s -U -dmS %s bash -lc <下記>\n' "${SCREEN:-screen}" "$2"
    printf 'claude: %s\n' "${CLA:-}"
    printf 'args: %s\n' "$4"
    printf 'env_unset: %s\n' "$unset_names"
    printf 'env_set(名前のみ): %s\n' "$set_names"
  } > "$WK_LAUNCH_DIAG_PATH/cmd.txt" 2>/dev/null || true
}

# 起動待ちタイムアウト時点の状況を残す。
wk_launch_diag_snapshot() { # $1=screen session name [$2=state.json path]
  local diag="${WK_LAUNCH_DIAG_PATH:-}" session="$1" state="${2:-}"
  [ -n "$diag" ] || return 0
  "${SCREEN:-screen}" -ls > "$diag/screen-ls.txt" 2>&1 || true
  # awk 自身のコマンド行に検索語が載らないよう、検索語は環境変数で渡す。
  /bin/ps -axo pid=,ppid=,etime=,stat=,command= 2>/dev/null \
    | WK_DIAG_CLA="${CLA:-}" WK_DIAG_SESSION="$session" awk '
        (ENVIRON["WK_DIAG_CLA"] != "" && index($0, ENVIRON["WK_DIAG_CLA"])) ||
        (ENVIRON["WK_DIAG_SESSION"] != "" && index($0, ENVIRON["WK_DIAG_SESSION"]))' \
    | wk_launch_diag_redact > "$diag/ps.txt" 2>/dev/null || true
  if [ -n "$state" ] && [ -f "$state" ]; then
    { printf '# %s\n' "$state"; cat "$state"; printf '\n'; } > "$diag/state.txt" 2>/dev/null || true
  else
    printf 'state.json: なし (%s)\n' "${state:--}" > "$diag/state.txt" 2>/dev/null || true
  fi
  if [ -f "$diag/claude.stderr" ]; then
    tail -n 50 "$diag/claude.stderr" > "$diag/claude-stderr-tail.txt" 2>/dev/null || true
  else
    printf '(claude.stderr なし)\n' > "$diag/claude-stderr-tail.txt" 2>/dev/null || true
  fi
  wk_launch_diag_mark snapshot "screen-ls.txt ps.txt state.txt claude-stderr-tail.txt"
}

wk_launch_diag_fail_suffix() { # FAIL 行の末尾に付ける " (診断: <path>)"
  [ -n "${WK_LAUNCH_DIAG_PATH:-}" ] || return 0
  printf ' (診断: %s)' "$WK_LAUNCH_DIAG_PATH"
}

# 依頼 id(wk-spawner 経由)から診断フォルダを探す。見つからなければ何も出さない。
wk_launch_diag_find_by_request() { # $1=request id
  local request_id="$1" root file content
  case "$request_id" in ''|*[!A-Za-z0-9_-]*) return 1;; esac
  root=$(wk_launch_diag_root)
  for file in "$root"/*/*/request_id; do
    [ -f "$file" ] || continue
    IFS= read -r content < "$file" || true
    if [ "$content" = "$request_id" ]; then
      printf '%s\n' "${file%/request_id}"
      return 0
    fi
  done
  return 1
}

# `wk launch-log` の1フォルダ分の要点表示。
wk_launch_diag_show() { # $1=diag dir
  local diag="$1" file
  printf '== %s\n' "$diag"
  [ -f "$diag/meta.txt" ] && sed 's/^/  /' "$diag/meta.txt"
  [ -f "$diag/request_id" ] && printf '  request_id: %s\n' "$(head -1 "$diag/request_id")"
  if [ -f "$diag/result" ]; then
    printf '  result: %s\n' "$(head -1 "$diag/result")"
  else
    printf '  result: (未記録: 実行中か、途中で終了)\n'
  fi
  if [ -f "$diag/cmd.txt" ]; then
    printf -- '-- cmd.txt\n'
    sed 's/^/  /' "$diag/cmd.txt"
  fi
  if [ -f "$diag/timeline.log" ]; then
    # 起動待ちの判定は毎回追記されるので、理由が変わった行と最後の行だけを出す。
    printf -- '-- timeline (判定が変わった行と最終行; 全%s行)\n' "$(wc -l < "$diag/timeline.log" | tr -d ' ')"
    awk -F '\t' '
      { key = $2 "\t" $3; if ($2 == "wait") { split($3, parts, " "); key = $2 "\t" parts[1] } }
      key != prev { print "  " $0; printed = NR } { prev = key; last = $0 }
      END { if (NR && printed != NR) print "  " last }' "$diag/timeline.log"
  fi
  for file in screen.stderr claude.stderr; do
    if [ -s "$diag/$file" ]; then
      printf -- '-- %s (末尾20行)\n' "$file"
      tail -n 20 "$diag/$file" | sed 's/^/  /'
    fi
  done
  for file in screen-ls.txt ps.txt state.txt; do
    if [ -f "$diag/$file" ]; then
      printf -- '-- %s (タイムアウト時点)\n' "$file"
      head -n 20 "$diag/$file" | sed 's/^/  /'
    fi
  done
}
wk_claude_tmp_root() { printf '%s\n' "${WK_CLAUDE_TMP_ROOT:-/private/tmp/claude-$(id -u)}"; }

wk_is_uuid() {
  [[ "$1" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]
}

wk_tmp_dir() { # wk 自身の一時ファイルの置き場
  local root sid pad
  if [ -n "${WK_TMP_DIR:-}" ]; then
    printf '%s\n' "$WK_TMP_DIR"
    return 0
  fi
  root=$(wk_claude_tmp_root)
  sid="${CLAUDE_CODE_SESSION_ID:-}"
  if wk_is_uuid "$sid"; then
    for pad in "$root"/*/"$sid"/scratchpad; do
      if [ -d "$pad" ] && [ ! -L "$pad" ] && [ -O "$pad" ]; then
        printf '%s/wk\n' "$pad"
        return 0
      fi
    done
  fi
  printf '%s/wk\n' "$root"
}

wk_ensure_private_dir() { # $1=dir -> 0700で作成(既存なら自分所有の実ディレクトリであることを確認)
  local d="$1"
  case "$d" in /*) ;; *) return 1;; esac
  [ -L "$d" ] && return 1
  if [ ! -d "$d" ]; then
    (umask 077 && mkdir -p -- "$d") || return 1
  fi
  [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ]
}

wk_mktemp() { # $1=prefix(既定 wk) -> wk_tmp_dir 配下の一時ファイルパス
  local dir
  dir=$(wk_tmp_dir)
  wk_ensure_private_dir "$dir" || return 1
  mktemp "$dir/${1:-wk}.XXXXXX"
}

wk_mktemp_d() { # $1=prefix(既定 wk) -> wk_tmp_dir 配下の一時ディレクトリパス
  local dir
  dir=$(wk_tmp_dir)
  wk_ensure_private_dir "$dir" || return 1
  mktemp -d "$dir/${1:-wk}.XXXXXX"
}

# Claude へ --append-system-prompt で渡す指示文(Codex 側の文面は wk_scratch.py)。
wk_claude_scratch_instructions() {
  printf '%s' '一時ファイル・作業用ファイルは /tmp 直下などに置かず、システムプロンプトの Environment に示されたこのセッション専用の scratchpad ディレクトリを使うこと。mktemp を使うときは -p でその scratchpad を指定する。成果物として残すものはリポジトリ等の本来の場所へ書く。'
}

# wk が作った区画(Codex 区画・退避区画・<root>/wk)のうち保持期間を過ぎたものを消す。
# Claude 本体の UUID 区画と cc-socks には触れない。失敗しても呼び出し元は止めない。
# 起動(wk new)を待たせないよう切り離して実行する。多重起動の排他と時間上限は wk_scratch.py 側
# (ロック + WK_SCRATCH_CLEANUP_BUDGET 秒(既定300)、超過分は次回へ持ち越し)。
# 完走後 WK_SCRATCH_CLEANUP_INTERVAL 秒(既定3600)は走査を省く(削除の判定は同じ、時期だけ遅れる)。
# WK_SCRATCH_CLEANUP_SYNC=1 なら従来どおり同期で実行する(テスト用)。
# WK_SCRATCH_CLEANUP=0 なら起動もしない(テストハーネスが本物の一時フォルダを掃除しないよう設定する)。
wk_scratch_cleanup() {
  [ "${WK_SCRATCH_CLEANUP:-1}" = 0 ] && return 0
  if [ "${WK_SCRATCH_CLEANUP_SYNC:-}" = 1 ]; then
    python3 "$WK_SCRIPT_DIR/wk_scratch.py" cleanup >/dev/null 2>&1 || true
  else
    ( trap '' HUP; exec python3 "$WK_SCRIPT_DIR/wk_scratch.py" cleanup </dev/null >/dev/null 2>&1 ) &
  fi
  return 0
}

# ---- 旧世代窓(GUIログイン世代)の検知 ----
# GUIログアウト/再ログインを跨いで残った窓は、既に消えた監査セッション(asid)に属し、
# launchd/Keychain に届かない(長時間動くclaude本体が Login expired から回復しない)。
# 窓の screen サーバーは起動した時点のasidを継承するので、起動時に asid を記録し、
# 現在の gui/<uid> ドメインの asid と比べて旧世代を判定する。root不要。

wk_asid_dir() { printf '%s\n' "${WK_ASID_DIR:-$HOME/.local/share/wk-spawn/asid}"; }

# 呼び出しプロセス自身の監査セッションID(getaudit_addr の auditinfo_addr offset 36)。
wk_self_asid() {
  WK_ASID_PY=1 python3 - <<'PY' 2>/dev/null
import ctypes, ctypes.util, struct
l = ctypes.CDLL(ctypes.util.find_library("System"))
b = ctypes.create_string_buffer(64)
if l.getaudit_addr(b, 64) != 0:
    raise SystemExit(1)
print(struct.unpack_from("i", b.raw, 36)[0])
PY
}

# 現在のGUIログインの handle(= 生きている asid)。テスト用に WK_GUI_ASID で上書き可。
wk_gui_asid() {
  if [ -n "${WK_GUI_ASID:-}" ]; then printf '%s\n' "$WK_GUI_ASID"; return 0; fi
  "${WK_LAUNCHCTL:-launchctl}" print "gui/$(id -u)" 2>/dev/null | awk '/^[[:space:]]*handle = [0-9]+/ { print $3; exit }'
}

wk_asid_record() { # $1=exact screen id $2=asid
  local dir
  dir=$(wk_asid_dir)
  mkdir -p "$dir" 2>/dev/null || return 1
  printf '%s\n' "$2" > "$dir/$1.asid.tmp.$$" && mv -f "$dir/$1.asid.tmp.$$" "$dir/$1.asid"
}

wk_asid_recorded() { # $1=exact screen id -> asid or empty
  local f
  f="$(wk_asid_dir)/$1.asid"
  [ -r "$f" ] && awk 'NR==1 && $1 ~ /^[0-9]+$/ { print $1 }' "$f"
}

# 記録の無い窓を、窓の中で一時窓を足して測る(claude本体には入力しない)。
# Attached の窓は一時窓で表示が切り替わるため触らない(rc=2)。
wk_asid_probe() { # $1=exact screen id -> stdout asid
  local S="$1" out asid i
  "$SCREEN" -ls 2>/dev/null | awk -v id="$S" '$1 == id && /Attached/ { f=1 } END { exit f ? 0 : 1 }' && return 2
  out=$(wk_mktemp wk-asid-probe) || return 1
  : > "$out"
  "$SCREEN" -S "$S" -X screen -t wk-asid-probe python3 "$WK_SCRIPT_DIR/wk-asid-probe.py" "$out" 2>/dev/null || { rm -f "$out"; return 1; }
  for i in 1 2 3 4 5 6 7 8 9 10; do
    [ -s "$out" ] && break
    sleep 0.5
  done
  asid=$(awk 'NR==1 && $1 ~ /^[0-9]+$/ { print $1 }' "$out")
  rm -f "$out"
  [ -n "$asid" ] || return 1
  printf '%s\n' "$asid"
}

# stdout: current|stale|unknown。 $1=exact screen id、$2=現在のgui asid
wk_generation_state() {
  local rec
  rec=$(wk_asid_recorded "$1")
  if [ -z "$rec" ] || [ -z "$2" ]; then printf 'unknown\n'; return 0; fi
  if [ "$rec" = "$2" ]; then printf 'current\n'; else printf 'stale\n'; fi
}

# 生きている画面に対応しない asid 記録(終了した窓の残骸)を消す。$1=生存中のexact screen id群(改行区切り)
wk_asid_prune() {
  local dir f id
  dir=$(wk_asid_dir)
  [ -d "$dir" ] || return 0
  for f in "$dir"/*.asid; do
    [ -e "$f" ] || continue
    id=$(basename "$f" .asid)
    printf '%s\n' "$1" | grep -qxF -- "$id" || rm -f -- "$f"
  done
  return 0
}

# wk-req --prompt-file で名前が省略された時の起動先解決。
# hints.conf(書式: 正規表現|プロジェクト名、#始まりと空行は無視)を上から照合する。
# 1プロジェクトだけに当たればその名前、当たりなしは ws、複数プロジェクトに当たれば
# ws にして候補を note に並べる。結果は WK_HINT_NAME / WK_HINT_NOTE に入れる。
wk_resolve_prompt_hint() { # $1=hints.conf $2=依頼文ファイル
  local conf="$1" prompt="$2" line re name hit first="" matched=()
  if [ -f "$conf" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in ''|'#'*) continue ;; esac
      re="${line%|*}"
      name="${line##*|}"
      [ -n "$re" ] && [ -n "$name" ] && [ "$re" != "$line" ] || continue
      hit=$(grep -Eo -m1 -e "$re" "$prompt" 2>/dev/null | head -n 1)
      [ -n "$hit" ] || continue
      case " ${matched[*]:-} " in
        *" $name "*) ;;
        *) matched+=("$name"); [ -n "$first" ] || first="$hit" ;;
      esac
    done < "$conf"
  fi
  case "${#matched[@]}" in
    0) WK_HINT_NAME=ws; WK_HINT_NOTE="hint=none" ;;
    1) WK_HINT_NAME="${matched[0]}"; WK_HINT_NOTE="hint=$first" ;;
    *) WK_HINT_NAME=ws
       WK_HINT_NOTE="hint=ambiguous candidates=$(IFS=,; printf '%s' "${matched[*]}")" ;;
  esac
}

# --- 起動モデル(--model) ---------------------------------------------------
# wk new --model <name> の値は claude の --model へそのまま渡す。値は spawner の
# .req 行(TAB区切り・単語分割で wk new へ渡る)と bash -lc 文字列を通るため、
# 空白・引用符・glob 文字を含まない英数字・.・_・- に限る(opus / sonnet /
# claude-opus-5-5 等)。
wk_model_name_valid() { # $1=model
  case "${1:-}" in
    ''|-*|*[!A-Za-z0-9._-]*) return 1 ;;
  esac
  return 0
}

# 起動時に明示されたモデルを論理名ごとに記録し、wk restart / resume で引き継ぐ。
# sid 台帳とは別ファイルにして台帳の書式・検証には触れない。
wk_model_file() { # $1=name
  printf '%s/.local/share/wk-spawn/model/%s.model\n' "$HOME" "$1"
}

wk_model_record() { # $1=name $2=model(空なら記録を消す=settings.json の既定に戻る)
  local file
  file=$(wk_model_file "$1")
  if [ -z "${2:-}" ]; then
    rm -f "$file"
    return
  fi
  mkdir -p "${file%/*}" || return 1
  printf '%s\n' "$2" > "$file.tmp.$$" && mv -f "$file.tmp.$$" "$file"
}

wk_model_recorded() { # $1=name -> 記録済みモデル(無い/不正なら何も出さず1)
  local file model=""
  file=$(wk_model_file "$1")
  [ -f "$file" ] && [ ! -L "$file" ] || return 1
  IFS= read -r model < "$file" || true
  wk_model_name_valid "$model" || return 1
  printf '%s\n' "$model"
}

# --- --auto 専用の worktree ---------------------------------------------------
# --auto で起動した論理名と worktree の対応。sc restart / resume は、この記録があり、
# 今もその専用 worktree の中だと確かめられた時だけ無人実行を引き継ぐ。
wk_auto_file() { # $1=name
  printf '%s/.local/share/wk-spawn/auto/%s.auto\n' "$HOME" "$1"
}

wk_auto_record() { # $1=name $2=worktree 内の起動先(空なら記録を消す)
  local file
  file=$(wk_auto_file "$1")
  if [ -z "${2:-}" ]; then
    rm -f "$file"
    return
  fi
  mkdir -p "${file%/*}" || return 1
  printf '%s\n' "$2" > "$file.tmp.$$" && mv -f "$file.tmp.$$" "$file"
}

# 起動してから .sid を書くまで(検出に失敗すれば書かれない)の作業フォルダ。
# wk_auto_worktree.py が、使用中の worktree を消さないために読む。
wk_launching_record() { # $1=sid dir $2=name $3=起動先
  printf '%s\n' "$3" > "$1/$2.launching.tmp.$$" && mv -f "$1/$2.launching.tmp.$$" "$1/$2.launching"
}

# 作業フォルダとは別にセッションへ渡したフォルダ(agy の --add-dir)。NUL 区切り。
# restart は渡し直さないが、会話が使い続けるかもしれないので、同じ名前の記録には足すだけにする。
wk_extra_dirs_record() { # $1=sid dir $2=name $3=起動先 $4...=--add-dir <dir> の並び
  local file="$1/$2.dirs" base="$3"
  shift 3
  while [ $# -ge 2 ]; do
    case "$2" in /*) printf '%s\0' "$2" ;; *) printf '%s\0' "$base/$2" ;; esac >> "$file" || return 1
    shift 2
  done
}

wk_auto_resumable() { # $1=name $2=dir -> 無人実行を引き継いでよければ 0
  local file recorded=""
  file=$(wk_auto_file "$1")
  [ -f "$file" ] && [ ! -L "$file" ] || return 1
  IFS= read -r recorded < "$file" || true
  [ -n "$recorded" ] && [ "$recorded" -ef "$2" ] || return 1
  "$(wk_python3)" "$WK_SCRIPT_DIR/wk_auto_worktree.py" --dedicated "$2" 2>/dev/null
}

WK_AUTO_SOURCE=""
WK_AUTO_DIR=""
WK_AUTO_PID=""
WK_AUTO_OUT=""
WK_AUTO_BEFORE=""

wk_last_job() { (set +u; printf '%s' "$!"); } # bash 3.2 の set -u では、未設定の $! を既定値付きでも読めない

wk_auto_checkout_finish() {
  local rc=0
  wait "$WK_AUTO_PID" || rc=$?
  # どこで中断されても、wk_auto_cleanup が場所を読み直せる順にする。
  WK_AUTO_DIR=$(cat "$WK_AUTO_OUT" 2>/dev/null) || WK_AUTO_DIR=""
  WK_AUTO_PID=""
  rm -f "$WK_AUTO_OUT"
  return "$rc"
}

# checkout の間も依頼の取り消しと期限を見る(フックが終わらないと spawner 全体が塞がるため)。
wk_auto_checkout() { # $1=dir -> WK_AUTO_DIR。取り消し時は REQUEST_CANCEL_REASON も入る
  REQUEST_CANCEL_REASON=""
  WK_AUTO_SOURCE="$1"
  WK_AUTO_BEFORE=$(wk_last_job)
  WK_AUTO_OUT=$(wk_mktemp wk-auto) || return 1
  "$(wk_python3)" "$WK_SCRIPT_DIR/wk_auto_worktree.py" --limited "$1" > "$WK_AUTO_OUT" &
  WK_AUTO_PID=$!
  while kill -0 "$WK_AUTO_PID" 2>/dev/null; do
    if [ -n "${WK_SPAWN_REQUEST_ID:-}" ] && request_is_cancelled "$WK_SPAWN_REQUEST_ID"; then
      kill -TERM "$WK_AUTO_PID" 2>/dev/null
      break
    fi
    sleep 0.2
  done
  wk_auto_checkout_finish
}

# エージェントを起動する前に終わった時だけ、作った worktree を片付ける。
wk_auto_cleanup() {
  # 片付けの途中で切り上げると worktree が残る。無視の設定は子の python・git にも引き継がれる。
  trap '' HUP INT QUIT TERM
  # 起動した直後、PID を控える前に中断された場合。
  if [ -z "$WK_AUTO_PID" ] && [ -e "$WK_AUTO_OUT" ]; then
    if [ "$(wk_last_job)" != "$WK_AUTO_BEFORE" ]; then WK_AUTO_PID=$!; else rm -f "$WK_AUTO_OUT"; fi
  fi
  if [ -n "$WK_AUTO_PID" ]; then
    kill -TERM "$WK_AUTO_PID" 2>/dev/null
    wk_auto_checkout_finish
  fi
  [ -n "$WK_AUTO_DIR" ] || return 0
  "$(wk_python3)" "$WK_SCRIPT_DIR/wk_auto_worktree.py" --remove "$WK_AUTO_SOURCE" "$WK_AUTO_DIR" \
    || printf 'NOTE: --auto worktree was left in place: %s\n' "$WK_AUTO_DIR" >&2
  WK_AUTO_DIR=""
}

# A successful probe checks only state-file creation, not screen or socket access.
wk_sandbox_preflight() {
  [ -n "${CODEX_SANDBOX:-}" ] || return 0
  local base="${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}"
  if ! python3 - "$base" <<'PYPROBE'
import os, sys, tempfile
p = os.path.abspath(sys.argv[1])
while not os.path.exists(p):
    parent = os.path.dirname(p)
    if parent == p: sys.exit(1)
    p = parent
try:
    fd, name = tempfile.mkstemp(prefix='.sc-probe-', dir=p)
    os.close(fd)
    os.unlink(name)
except OSError:
    sys.exit(1)
PYPROBE
  then
    printf 'sc: cannot write state directory %s; run outside the sandbox or add the state directory to sandbox_workspace_write.writable_roots in Codex configuration. For sc new --agent codex, --auto affects the child sandbox only.\n' "$base" >&2
    return 1
  fi
}

request_is_cancelled() { # $1=id; return 0 if this request must not start
  local request_id="$1" owner_file owner_pid owner_deadline owner_start now current_start
  REQUEST_CANCEL_REASON=""
  if [ -e "$REQ/$request_id.cancel" ]; then
    REQUEST_CANCEL_REASON="cancel-marker"
    return 0
  fi
  owner_file="$REQ/$request_id.owner"
  [ -f "$owner_file" ] || return 1
  IFS=$'\t' read -r owner_pid owner_deadline owner_start < "$owner_file" || {
    REQUEST_CANCEL_REASON="owner-read-failed"
    return 0
  }
  case "$owner_pid" in ''|*[!0-9]*) REQUEST_CANCEL_REASON="owner-pid-invalid"; return 0;; esac
  if [ -n "$owner_deadline" ]; then
    case "$owner_deadline" in *[!0-9]*) REQUEST_CANCEL_REASON="owner-deadline-invalid"; return 0;; esac
    now=$(date +%s)
    if [ "$now" -ge "$owner_deadline" ]; then
      REQUEST_CANCEL_REASON="owner-deadline-expired"
      return 0
    fi
  fi
  if ! kill -0 "$owner_pid" 2>/dev/null; then
    REQUEST_CANCEL_REASON="owner-not-alive"
    return 0
  fi
  # kill -0はPID再利用を見分けられない。要求元が記録したプロセス開始時刻と現在の
  # 開始時刻を突き合わせ、deadline内にownerが死んで同pidが別プロセスへ再利用された
  # ケースを検知する(owner_startが空なら旧フォーマットとして従来通りスキップ)。
  # LC_ALL=C TZ=UTCはsc-req側と表示形式を一致させるため固定(locale/TZ差異による
  # 誤判定=生存中の同一pidをowner-pid-reused扱いする事故を防ぐ)。
  # "unknown"はsc-req側でps取得自体に失敗した印。旧フォーマット(フィールド無し
  # で空)とは区別し、真偽を確認できない以上fail-closedでcancel扱いにする。
  if [ -n "$owner_start" ]; then
    if [ "$owner_start" = "unknown" ]; then
      REQUEST_CANCEL_REASON="owner-start-unknown"
      return 0
    fi
    # psをsedへパイプすると(pipefail無しでは)psの非0終了が隠れるため、ps自体の
    # 終了statusを直接確認する(sedへの整形は別コマンドに分離)。
    current_start=$(LC_ALL=C TZ=UTC ps -o lstart= -p "$owner_pid" 2>/dev/null)
    if [ $? -ne 0 ]; then
      REQUEST_CANCEL_REASON="owner-pid-reused"
      return 0
    fi
    current_start=$(printf '%s' "$current_start" | sed 's/^ *//;s/ *$//')
    if [ -z "$current_start" ] || [ "$current_start" != "$owner_start" ]; then
      REQUEST_CANCEL_REASON="owner-pid-reused"
      return 0
    fi
  fi
  return 1
}
