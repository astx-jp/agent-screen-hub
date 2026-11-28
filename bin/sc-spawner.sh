#!/bin/bash
# sc-spawner — system LaunchDaemon として常駐し、リクエストディレクトリを監視して
# `sc new <name> [args]` を代行起動する。
#
# 目的: launcher の Claude Bash ツールは screen を刈り取るため直接 sc new できない。
# このデーモン（launchd 配下・刈り取りツリー外）に起動を肩代わりさせることで、
# Claude は requests/ にファイルを1個置くだけでセッションを起こせる。
# system ドメインなので GUI ログイン前（ヘッドレス）でも動く。
#
# 連携クライアント: ~/.local/bin/sc-req
# プロトコル:
#   - requests/<id>.req に  "<name>\t<extra-args>"  を1行で書く（atomic に mv）
#     @argv-v1 の extra-args は NUL 区切りの argv を base64 で保持する
#   - sc-req は同じ id の .owner（pid\tdeadline）を先に置き、中断時は .cancel を置く
#   - 本デーモンが拾って sc new し、results/<id>.result に "OK ..." / "FAIL ..." を書く

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export TERM=xterm-256color

WK_SPAWNER_PATH="${BASH_SOURCE[0]}"
while [ -h "$WK_SPAWNER_PATH" ]; do
  WK_SPAWNER_DIR="$(cd -P "$(dirname "$WK_SPAWNER_PATH")" && pwd)"
  WK_SPAWNER_TARGET="$(readlink "$WK_SPAWNER_PATH")"
  case "$WK_SPAWNER_TARGET" in
    /*) WK_SPAWNER_PATH="$WK_SPAWNER_TARGET" ;;
    *) WK_SPAWNER_PATH="$WK_SPAWNER_DIR/$WK_SPAWNER_TARGET" ;;
  esac
done
WK_SPAWNER_DIR="$(cd -P "$(dirname "$WK_SPAWNER_PATH")" && pwd)"
# shellcheck source=bin/wk-common.sh
. "$WK_SPAWNER_DIR/wk-common.sh"

set -a
wk_load_hub_config
set +a
BASE="${WK_SPAWN_BASE:-$HOME/.local/share/wk-spawn}"
REQ="$BASE/requests"; RES="$BASE/results"; LOG="$BASE/spawner.log"
SID_DIR="$HOME/.local/share/wk-spawn/sid"
mkdir -p "$REQ" "$RES"
chmod 700 "$BASE" "$REQ" "$RES" 2>/dev/null

log(){ echo "[$(date '+%F %T')] $*" >> "$LOG"; }

# ownerがある新プロトコルの依頼は、cancel marker・deadline・要求元PIDを確認する。
# ownerなしは旧クライアントとの互換のため従来どおり処理する。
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

request_cleanup() { # $1=id
  rm -f "$REQ/$1.owner" "$REQ/$1.cancel" "$REQ/$1.ctx"
}

request_cancel() { # $1=id $2=reason
  local request_id="$1" reason="$2"
  log "id=$request_id cancelled: $reason"
  printf 'FAIL cancelled: %s\n' "$reason" > "$RES/$request_id.result"
  request_cleanup "$request_id"
}

cancel_grace="${WK_SPAWN_CANCEL_GRACE_SEC:-1}"
[[ "$cancel_grace" =~ ^[0-9]+(\.[0-9]+)?$ ]] || cancel_grace=1

# --- 起動診断 -------------------------------------------------------------------
# 依頼は1件ずつ直列に処理する(下の for ループで sc new の終了を待ってから次へ進む)。
# そのため sc new が長引くと後続の依頼は claim されないまま待たされ、sc-req 側が先に
# タイムアウトして .req を取り下げると spawner.log には何も残らなかった。
#   - sc new の全出力を依頼別に spawner-out/<id>.out へ残す(spawner.log は1行に潰れるため)
#   - 実行中は spawner.current に「依頼id\t名前\t開始epoch」を置き、sc-req の待ち切れ報告に使う
#   - 実行中に届いた依頼は "queued: waiting for id=..." として記録し、長引けば定期的に経過を出す
#   - 生存確認用に spawner.pid を置く
OUT_DIR="$BASE/spawner-out"
CURRENT="$BASE/spawner.current"
PIDFILE="$BASE/spawner.pid"
mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR" 2>/dev/null
spawn_wait_poll="${WK_SPAWN_WAIT_POLL_SEC:-1}"
[[ "$spawn_wait_poll" =~ ^[0-9]+(\.[0-9]+)?$ ]] || spawn_wait_poll=1
spawn_progress_sec="${WK_SPAWN_PROGRESS_SEC:-60}"
[[ "$spawn_progress_sec" =~ ^[0-9]+$ ]] || spawn_progress_sec=60
spawn_out_keep_days="${WK_SPAWN_OUT_KEEP_DAYS:-14}"
[[ "$spawn_out_keep_days" =~ ^[0-9]+$ ]] || spawn_out_keep_days=14
WK_NEW_CHILD=""

utc_stamp() { date -u -r "$1" '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || date -u -d "@$1" '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || printf '%s' "$1"; }
file_mtime() { stat -f %m "$1" 2>/dev/null || stat -c %Y "$1" 2>/dev/null; }

# sc new を子プロセスで走らせ、終わるまで待つ間に後続の依頼と経過をログに出す。
# 結果: WK_NEW_OUT(全出力) WK_NEW_RC(終了コード)
run_wk_new() { # $1=id $2=name $3=extra args or @argv-v1 payload
  local request_id="$1" request_name="$2" request_extra="$3"
  local out_file="$OUT_DIR/$1.out" start now end last_progress queued_file queued_id queued_count seen=" "
  local arg count
  local -a request_args=()
  case "$request_extra" in
    '@argv-v1 '*)
      while IFS= read -r -d '' arg; do
        request_args+=("$arg")
      done < <(printf '%s' "${request_extra#* }" | /usr/bin/base64 --decode && printf 'wk-argv-end\0')
      count="${#request_args[@]}"
      if [ "$count" -le 1 ] || [ "${request_args[$((count - 1))]}" != wk-argv-end ]; then
        WK_NEW_OUT="invalid @argv-v1 request"
        WK_NEW_RC=1
        return
      fi
      unset 'request_args[count - 1]'
      ;;
    *)
      # Preserve the established word-split request format.
      # shellcheck disable=SC2206
      request_args=($request_extra)
      ;;
  esac
  local sc_command
  if [ -x "$WK_SPAWNER_DIR/sc" ]; then
    sc_command="$WK_SPAWNER_DIR/sc"
  elif ! sc_command=$(command -v sc || command -v wk); then
    WK_NEW_RC=127
    WK_NEW_OUT="sc: command not found"
    return 0
  fi
  start=$(date +%s)
  printf '%s\t%s\t%s\n' "$request_id" "$request_name" "$start" > "$CURRENT"
  WK_SPAWN_REQUEST_ID="$request_id" "$sc_command" new "$request_name" "${request_args[@]+"${request_args[@]}"}" > "$out_file" 2>&1 &
  WK_NEW_CHILD=$!
  last_progress=$start
  while kill -0 "$WK_NEW_CHILD" 2>/dev/null; do
    queued_count=0
    for queued_file in "$REQ"/*.req; do
      queued_count=$((queued_count + 1))
      queued_id=$(basename "$queued_file" .req)
      case "$seen" in *" $queued_id "*) continue ;; esac
      seen="$seen$queued_id "
      now=$(date +%s)
      log "id=$queued_id queued: waiting for id=$request_id (sc new $request_name running $((now - start))s)"
    done
    now=$(date +%s)
    if [ $((now - last_progress)) -ge "$spawn_progress_sec" ]; then
      log "id=$request_id still running sc new $request_name elapsed=$((now - start))s queued=$queued_count"
      last_progress=$now
    fi
    sleep "$spawn_wait_poll"
  done
  wait "$WK_NEW_CHILD"
  WK_NEW_RC=$?
  WK_NEW_CHILD=""
  end=$(date +%s)
  rm -f "$CURRENT"
  WK_NEW_OUT=$(cat "$out_file" 2>/dev/null)
  log "id=$request_id finished rc=$WK_NEW_RC elapsed=$((end - start))s start=$(utc_stamp "$start") end=$(utc_stamp "$end") output=$out_file"
}

spawner_stop() {
  if [ -n "$WK_NEW_CHILD" ]; then
    log "sc-spawner stopping (pid $$) while sc new pid=$WK_NEW_CHILD is still running (left running)"
  else
    log "sc-spawner stopping (pid $$)"
  fi
  rm -f "$PIDFILE" "$CURRENT"
  exit 0
}

trap spawner_stop SIGTERM SIGINT
printf '%s\n' "$$" > "$PIDFILE"
rm -f "$CURRENT"
log "sc-spawner started (pid $$, user $(id -un))"

worker_ids=()
worker_pids=()
while :; do
  shopt -s nullglob
  for f in "$REQ"/*.req; do
    id=$(basename "$f" .req)
    req_mtime=$(file_mtime "$f")
    line=$(head -1 "$f" 2>/dev/null)
    claim_at=$(date +%s)
    if [[ "$req_mtime" =~ ^[0-9]+$ ]]; then
      log "id=$id claimed queued_sec=$((claim_at - req_mtime)) requested_at=$(utc_stamp "$req_mtime")"
    else
      log "id=$id claimed"
    fi
    if [[ "$line" == $'@run-v1\t'"$id" && "$id" =~ ^run-[0-9a-f]{32}$ ]]; then
      inflight=""
      for i in "${!worker_ids[@]}"; do
        if kill -0 "${worker_pids[$i]}" 2>/dev/null; then
          [ "${worker_ids[$i]}" != "$id" ] || inflight=1
        else
          wait "${worker_pids[$i]}" 2>/dev/null || true
          unset 'worker_ids[i]' 'worker_pids[i]'
        fi
      done
      [ -z "$inflight" ] || continue
      (
        set -- "$BASE"
        set -a
        wk_load_hub_config
        set +a
        export WK_SPAWN_BASE="$1"
        WK_SCREEN="$(wk_find_screen)" "$(wk_python3)" "$WK_SPAWNER_DIR/sc-run.py" worker "$id" </dev/null >/dev/null 2>&1
        worker_status=$?
        if [ "$worker_status" -eq 75 ]; then exit 0; fi
        if [ ! -f "$1/runs/$id/result.json" ]; then
          result_tmp="$1/runs/$id/.spawner-result-$$"
          if printf '{"v":1,"id":"%s","status":"error","exit_code":1,"result":"FAIL worker exited without result (exit %s)"}\n' "$id" "$worker_status" > "$result_tmp"; then
            ln "$result_tmp" "$1/runs/$id/result.json" 2>/dev/null || {
              [ -f "$1/runs/$id/result.json" ] || log "id=$id failed to save worker failure result"
            }
          else
            log "id=$id failed to save worker failure result"
          fi
          rm -f "$result_tmp"
        fi
        [ ! -f "$1/runs/$id/result.json" ] || rm -f "$1/requests/$id.req"
      ) &
      worker_ids+=("$id")
      worker_pids+=("$!")
      log "id=$id run worker started pid=$!"
      continue
    fi
    rm -f "$f"
    if request_is_cancelled "$id"; then
      request_cancel "$id" "$REQUEST_CANCEL_REASON"
      continue
    fi
    sleep "$cancel_grace"
    if request_is_cancelled "$id"; then
      request_cancel "$id" "$REQUEST_CANCEL_REASON"
      continue
    fi
    name=${line%%$'\t'*}
    extra=""
    [ "$line" != "$name" ] && extra=${line#*$'\t'}

    # name バリデーション（英数 _ - のみ）
    case "$name" in
      ''|*[!A-Za-z0-9_-]*)
        log "reject id=$id bad-name='$name'"
        echo "FAIL bad-name" > "$RES/$id.result"
        request_cleanup "$id"
        continue;;
    esac

    # 持ち主が死んだ残骸ソケットは「起動中」と誤認するため先に片付ける(生存PIDは触らない)。
    for reaped in $(PFX=wk- LEGACY_PFX=rc- SCREEN=screen wk_reap_dead_sockets "$name"); do
      log "id=$id reaped-dead-socket $reaped"
    done
    # Encoded requests carry an explicit agent for non-Claude sessions. Only Claude can use
    # the legacy retry shortcut; sc-req still verifies the live process and cwd.
    retry_allowed=""
    if [[ "$extra" != '@argv-v1 '* ]]; then
      retry_allowed=1
    else
      decoded_args=()
      while IFS= read -r -d '' arg; do decoded_args+=("$arg"); done < <(printf '%s' "${extra#* }" | /usr/bin/base64 --decode 2>/dev/null && printf 'wk-argv-end\0')
      retry_agent=""
      retry_agent_seen=""
      count="${#decoded_args[@]}"
      if [ "$count" -le 1 ] || [ "${decoded_args[$((count - 1))]}" != wk-argv-end ]; then
        decoded_args=()
      else
        unset 'decoded_args[count - 1]'
      fi
      for ((i=0; i<${#decoded_args[@]}; i++)); do
        case "${decoded_args[$i]}" in
          --agent)
            i=$((i+1))
            if [ -n "$retry_agent_seen" ] || [ "$i" -ge "${#decoded_args[@]}" ]; then
              retry_agent=invalid; break
            fi
            retry_agent_seen=1
            retry_agent="${decoded_args[$i]}" ;;
          --resume|-r|--config-dir|--effort|--add-dir|--model|--base-name)
            i=$((i+1)) ;;
        esac
      done
      if [ "$count" -gt 1 ] && [ "${#decoded_args[@]}" -gt 0 ]; then
        [ -n "$retry_agent_seen" ] || retry_agent=claude
        [ "$retry_agent" != claude ] || retry_allowed=1
      fi
    fi
    if [ -n "$retry_allowed" ] && screen -ls 2>/dev/null | grep -q "\.wk-$name[[:space:]]"; then
      log "id=$id already-running wk-$name"
      echo "OK already-running" > "$RES/$id.result"
      request_cleanup "$id"
      continue
    fi

    # sleep中だけでなく、実行直前にも再確認してclaim直後の中断を取りこぼさない。
    if request_is_cancelled "$id"; then
      request_cancel "$id" "$REQUEST_CANCEL_REASON"
      continue
    fi

    # ここを越えると sc new が同名screenを作り得るが、request id とscreenの安全な
    # 所有対応はない。別依頼の窓を誤停止しないため、cancelはこの直前までだけ受け付ける。
    log "id=$id spawning: sc new $name $extra"
    run_wk_new "$id" "$name" "$extra"
    out="$WK_NEW_OUT"
    if [ "$WK_NEW_RC" -ne 0 ]; then
      # session may already be alive, but sc new could not establish the
      # durable sid binding.  Do not turn that fail-closed result into OK.
      if [ "$WK_NEW_RC" -eq 3 ]; then
        printf '%s\n' "$out" > "$RES/$id.result"
      else
        printf 'FAIL %s\n' "$out" > "$RES/$id.result"
      fi
      log "id=$id FAIL sc new exited nonzero: $out"
      request_cleanup "$id"
      continue
    fi
    log "id=$id wk-output: $out"

    # sc new が返した世代とSIDが、append-only世代ファイルと
    # 現行ポインタの両方に一致していることを確認する。名前だけでOKにしない。
    generation=$(wk_sid_current_generation "$SID_DIR" "$name") || generation=""
    expected_sid=$(cut -f1 "$SID_DIR/$name.sid" 2>/dev/null) || expected_sid=""
    generation_sid=""
    if [ -n "$generation" ] && [ -n "$expected_sid" ] \
      && wk_sid_generation_matches_current "$SID_DIR" "$name" "$generation"; then
      generation_file=$(wk_sid_generation_path "$SID_DIR" "$name" "$generation")
      generation_sid=$(cut -f1 "$generation_file" 2>/dev/null)
    fi

    # screen が立ったかと、期待世代SIDの一致で判定
    ok=""
    for _ in 1 2 3 4 5 6; do
      screen -ls 2>/dev/null | grep -q "\.wk-$name[[:space:]]" && { ok=1; break; }
      sleep 0.5
    done
    if [ -n "$ok" ] && [ -n "$generation" ] && [ -n "$expected_sid" ] && [ "$generation_sid" = "$expected_sid" ]; then
      printf 'OK spawned generation=%s sid=%s\n' "$generation" "$expected_sid" > "$RES/$id.result"
      log "id=$id OK wk-$name alive generation=$generation sid=$expected_sid"
    else
      echo "FAIL $out" > "$RES/$id.result"
      log "id=$id FAIL wk-$name screen-or-generation-mismatch generation=$generation expected-sid=$expected_sid actual-sid=$generation_sid"
    fi
    request_cleanup "$id"
  done
  # results の取り残し掃除（10分以上前のものを削除）
  find "$RES" -name '*.result' -mmin +10 -delete 2>/dev/null
  # 依頼別の sc new 出力は既定14日で掃除する。
  find "$OUT_DIR" -name '*.out' -mtime +"$spawn_out_keep_days" -delete 2>/dev/null
  # cancelで先に.reqを消した依頼だけ、状態ファイルを遅延掃除する。未処理.req付きの
  # owner/cancelは保持し、後続のspawnerが必ずcancelとして扱えるようにする。
  for state in "$REQ"/*.owner "$REQ"/*.cancel "$REQ"/*.ctx; do
    [ -f "$state" ] || continue
    state_id="${state##*/}"
    state_id="${state_id%.*}"
    [ -f "$REQ/$state_id.req" ] && continue
    if [ -f "$CURRENT" ] && [ "$(cut -f1 "$CURRENT" 2>/dev/null)" = "$state_id" ]; then continue; fi
    find "$state" -mmin +10 -delete 2>/dev/null
  done
  sleep 1
done
