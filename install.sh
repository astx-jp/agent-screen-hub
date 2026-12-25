#!/usr/bin/env bash
# install.sh — agent-wk のインストーラ。
#
# デフォルト(引数無し)は非破壊的な初期化のみ行う:
#   - ~/.config/sc/ を作成し、無いファイルだけ config/*.example からコピーする
#     (既存の実データ入り設定ファイルは絶対に上書きしない)
#     旧 ~/.config/rc/ は自動で移動・変更しない
#   - plist を ~/.config/sc/launchagents に確認用として生成する
#     Label / パス中のユーザー名・uid・HOME・launchd label接頭辞は全てこのスクリプトが
#     $USER / $(id -u) / $HOME から自動導出する(手で書く必要はない)。
#
# 実際に ~/.local/bin へ symlink する・launchd に登録する操作は明示フラグでのみ実行する。
# 既存ファイルを上書きする場合は削除せず必ず "<name>.orig" に退避してから symlink する。
#
# Usage:
#   ./install.sh                 config初期化 + plist生成(旧ジョブと競合する新 plist は保留)
#   ./install.sh --link          bin/* を ~/.local/bin へ symlink する(既存は .orig へ退避)
#   ./install.sh --test-link     bin/* を ~/.local/bin/<name>-new-test として symlink する
#                                 (本番名には一切触れない。切替前の動作確認用)
#   ./install.sh --load-agent    spawner の plist を配置し launchctl bootstrap する
#                                 (同名 label が既に稼働中なら何もせず案内のみ表示する)
#   ./install.sh --unlink-test   --test-link で作った <name>-new-test symlink を削除する
#   ./install.sh --render-only <dir>
#                                 launchagents/*.plist.template を実際の ~/Library/LaunchAgents
#                                 には一切触れず <dir> へ展開するだけ(検証・diff確認用)。
#                                 *-system テンプレート(例: wk-spawner-system。
#                                 /Library/LaunchDaemons向けのsystem daemon版、sudo要)は
#                                 ここでだけレンダリングされる。配置・launchctl登録は
#                                 このスクリプトの範囲外(常に手動、docs/参照)。
#
# 環境変数で配置先を上書き可能(テスト用):
#   WK_INSTALL_BIN_DIR (既定: ~/.local/bin)
#   WK_CONF_DIR         (既定: ~/.config/sc)
#   WK_LAUNCHAGENTS_DIR (既定: ~/Library/LaunchAgents)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${WK_INSTALL_BIN_DIR:-$HOME/.local/bin}"
CONF_DIR="${WK_CONF_DIR:-$HOME/.config/sc}"
LA_DIR="${WK_LAUNCHAGENTS_DIR:-$HOME/Library/LaunchAgents}"

# 自動導出値。ユーザーには一切設定させない(bin/_lib.sh のLABEL_PREFIX導出規則と揃える:
# ドット等の英数字以外を含むユーザー名でも有効な launchd label になるよう '-' に正規化)。
WK_USER="${USER:-$(id -un)}"
LABEL_PREFIX="com.$(printf '%s' "$WK_USER" | tr -c 'a-zA-Z0-9\n' '-')"
UID_VAL="$(id -u)"

BIN_NAMES=(
  sc sc-req sc-mcp wk wk-req wk-mcp sc-spawn sc-spawner.sh wk-spawn wk-spawner.sh wk-usage.py wk-docker wk-host-token-refresh
  _lib.sh claude-auth-healthcheck.sh claude-auth-relogin.sh
  claude-remote-creds-sync.py claude-remote-host.sh version-watch.sh
)

mode="init"
render_dir=""
case "${1:-}" in
  --link) mode="link" ;;
  --test-link) mode="test-link" ;;
  --unlink-test) mode="unlink-test" ;;
  --load-agent) mode="load-agent" ;;
  --render-only) mode="render-only"; render_dir="${2:-}" ;;
  "") mode="init" ;;
  *) echo "unknown option: $1" >&2; exit 1 ;;
esac

init_config() {
  mkdir -p "$CONF_DIR"
  local copied=0
  for example in "$SCRIPT_DIR"/config/*.example; do
    [ -f "$example" ] || continue
    local base target
    base="$(basename "$example" .example)"
    target="$CONF_DIR/$base"
    if [ "$base" = sc.conf ]; then
      target="${SC_CONF_FILE:-${WK_CONF_DIR:+$WK_CONF_DIR/sc.conf}}"
      target="${target:-$HOME/.config/sc/sc.conf}"
      mkdir -p "$(dirname "$target")"
    fi
    if [ -e "$target" ] || [ -L "$target" ]; then
      echo "skip (already exists): $target"
    else
      cp "$example" "$target"
      chmod 600 "$target"
      echo "created: $target  (要編集: 実データを書き込んでください)"
      copied=$((copied + 1))
    fi
  done
  if [ "$copied" -eq 0 ]; then echo "config: 変更なし(全ファイル既存)"; fi
}

# resolve_rc_name: RC_NAME(remote-controlホストの表示名)の解決。
# ~/.config/sc/sc.conf に RC_NAME があればそれを優先し、無ければ `hostname -s`
# (bin/_lib.sh の実行時デフォルトと同じ優先順位)。
resolve_rc_name() {
  local conf="${SC_CONF_FILE:-${WK_CONF_DIR:+$WK_CONF_DIR/sc.conf}}" v=""
  conf="${conf:-$HOME/.config/sc/sc.conf}"
  if [ -f "$conf" ]; then
    v=$(grep -E '^[[:space:]]*(export[[:space:]]+)?RC_NAME=' "$conf" 2>/dev/null \
      | tail -1 | sed -E 's/^[[:space:]]*(export[[:space:]]+)?RC_NAME=//' \
      | tr -d '"'"'"'')
  fi
  if [ -n "$v" ]; then
    echo "$v"
  else
    hostname -s 2>/dev/null || echo "localhost"
  fi
}

# render_template: $1=テンプレートファイル -> レンダリング結果をstdoutへ。
# プレースホルダ: __HOME__ __UID__ __LABEL_PREFIX__ __RC_NAME__ __LOCAL_BIN__
# (新規テンプレート共通)に加え、既存 wk-spawner テンプレートの
# __WK_BIN_DIR__ / __WK_HOME__ / __WK_WORKDIR__ も後方互換で処理する。
# __WK_USER__ は system LaunchDaemon(UserName key)用の素のユーザー名
# (LABEL_PREFIXのように'-'正規化しない。dsclが認識する実際の短縮名が要るため)。
# Label行の "com.example.<short>" は "<LABEL_PREFIX>.<short>" に置換する。
render_template() {
  local tmpl="$1" short rc_name
  short="$(basename "$tmpl" .plist.template)"
  short="${short#com.example.}"
  rc_name="$(resolve_rc_name)"
  sed \
    -e "s#com\.example\.${short}#${LABEL_PREFIX}.${short}#g" \
    -e "s#__HOME__#${HOME}#g" \
    -e "s#__UID__#${UID_VAL}#g" \
    -e "s#__LABEL_PREFIX__#${LABEL_PREFIX}#g" \
    -e "s#__RC_NAME__#${rc_name}#g" \
    -e "s#__LOCAL_BIN__#${BIN_DIR}#g" \
    -e "s#__WK_USER__#${WK_USER}#g" \
    -e "s#__WK_BIN_DIR__#${BIN_DIR}#g" \
    -e "s#__WK_HOME__#${HOME}#g" \
    -e "s#__WK_WORKDIR__#${HOME}#g" \
    "$tmpl"
}

# A legacy plist can be loaded at the next login even if it is not currently registered.
legacy_job_exists() { # $1 = old short name
  local short="$1" label="${LABEL_PREFIX}.$1"
  [ -e "${WK_LEGACY_LAUNCHAGENTS_DIR:-$LA_DIR}/$label.plist" ] && return 0
  [ -e "${WK_LAUNCHDAEMONS_DIR:-/Library/LaunchDaemons}/$label.plist" ] && return 0
  launchctl print "gui/${UID_VAL}/${label}" >/dev/null 2>&1 && return 0
  launchctl print "system/${label}" >/dev/null 2>&1 && return 0
  return 1
}

legacy_migration_notice() {
  echo "旧ジョブ $1 が存在します。利用者が旧ジョブを停止・登録解除し、旧 plist を取り除いてから ./install.sh を再実行し、必要なら --load-agent を実行してください。"
}

generate_plists() {
  mkdir -p "$LA_DIR"
  local tmpl short label out candidate old_short matched n
  for tmpl in "$SCRIPT_DIR"/launchagents/*.plist.template; do
    [ -f "$tmpl" ] || continue
    short="$(basename "$tmpl" .plist.template)"
    short="${short#com.example.}"
    if [ "${SC_SETUP_SPAWNER_ONLY:-0}" = 1 ] && [ "$short" != sc-spawner ]; then
      continue
    fi
    # *-system は /Library/LaunchDaemons 向け(UserName key でroot以外として動く
    # system daemon)の手動導入専用テンプレート。$LA_DIR(~/Library/LaunchAgents)
    # へ自動生成すると混乱するため、通常のinit/生成対象からは除外する
    # (--render-onlyでは他テンプレートと同様にレンダリングされる)。
    case "$short" in *-system) continue ;; esac
    # sc-mcp は任意のサーバー。利用者が --render-only で生成して手動で導入する。
    case "$short" in sc-mcp) continue ;; esac
    label="${LABEL_PREFIX}.${short}"
    out="$LA_DIR/${label}.plist"
    candidate="$out.new"
    n=0
    while [ -e "$candidate" ] || [ -L "$candidate" ]; do
      n=$((n + 1)); candidate="$out.new.$n"
    done
    render_template "$tmpl" > "$candidate"
    case "$short" in
      sc-*)
        old_short="wk-${short#sc-}"
        matched=""
        if legacy_job_exists "$old_short"; then matched="$old_short"
        elif [ "$short" = sc-spawner ] && legacy_job_exists wk-spawner-system; then matched=wk-spawner-system
        fi
        if [ -n "$matched" ]; then
          echo "旧ジョブとの競合を避けるため保留: $candidate"
          legacy_migration_notice "$matched"
          [ ! -e "$out" ] || echo "既存 plist は変更しません: $out"
          if [ "$short" = sc-spawner ] && { [ -e "$out" ] || [ -e "${WK_LEGACY_LAUNCHAGENTS_DIR:-$LA_DIR}/$label.plist" ]; }; then
            echo "警告: 次回ログイン時に両 spawner が起動する可能性があります。利用者が plist とジョブを確認し、手動で競合を解消してください。"
          fi
          continue
        fi
        # Older installers may have held customized files; never replace them with defaults.
        if [ ! -e "$out" ] && compgen -G "$out.blocked*" >/dev/null; then
          echo "保留された plist を確認し手動で復元してください: $out.blocked*"
          continue
        fi
        ;;
    esac
    if [ -f "$out" ] && cmp -s "$out" "$candidate"; then
      rm -f "$candidate"
      echo "plist: 変更なし: $out"
    elif [ -e "$out" ] || [ -L "$out" ]; then
      echo "plist: 既存ファイルと差分あり。上書きせず並べて出力: $candidate"
      echo "       確認のうえ手動で置き換えてください(稼働中デーモンは自動で再起動しません)。"
    else
      mv "$candidate" "$out"
      echo "created: $out"
    fi
    echo "  label=$label"
  done
}

render_only() {
  local outdir="$1"
  if [ -z "$outdir" ]; then
    echo "usage: install.sh --render-only <dir>" >&2
    exit 1
  fi
  mkdir -p "$outdir"
  local tmpl short label out
  for tmpl in "$SCRIPT_DIR"/launchagents/*.plist.template; do
    [ -f "$tmpl" ] || continue
    short="$(basename "$tmpl" .plist.template)"
    short="${short#com.example.}"
    label="${LABEL_PREFIX}.${short}"
    out="$outdir/${label}.plist"
    render_template "$tmpl" > "$out"
    echo "rendered: $out"
  done
}

link_bin() {
  local suffix="${1:-}"  # "" = 本番名 / "-new-test" = 検証用サブ名
  mkdir -p "$BIN_DIR"
  for name in "${BIN_NAMES[@]}"; do
    local src="$SCRIPT_DIR/bin/$name"
    local dst="$BIN_DIR/${name}${suffix}"
    [ -f "$src" ] || continue
    if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then
      echo "already linked: $dst"
      continue
    fi
    if [ -e "$dst" ] || [ -L "$dst" ]; then
      if [ -n "$suffix" ]; then
        echo "REFUSE: $dst が既に存在します(test-link用の名前が衝突)。手動確認してください。" >&2
        continue
      fi
      local bak="${dst}.orig"
      if [ -e "$bak" ]; then
        echo "REFUSE: $dst を退避しようとしましたが $bak が既に存在します。手動確認してください。" >&2
        continue
      fi
      mv "$dst" "$bak"
      echo "backed up: $dst -> $bak"
    fi
    ln -s "$src" "$dst"
    echo "linked: $dst -> $src"
  done
}

unlink_test() {
  for name in "${BIN_NAMES[@]}"; do
    local dst="$BIN_DIR/${name}-new-test"
    if [ -L "$dst" ]; then
      rm -f "$dst"
      echo "removed: $dst"
    fi
  done
}

load_agent() {
  local label="${LABEL_PREFIX}.sc-spawner"
  local plist="$LA_DIR/${label}.plist"
  local old_short
  for old_short in wk-spawner wk-spawner-system; do
    if legacy_job_exists "$old_short"; then
      legacy_migration_notice "$old_short"
      return 0
    fi
  done
  [ -f "$plist" ] || { echo "plist not found (run without flags first): $plist" >&2; exit 1; }
  if launchctl print "gui/${UID_VAL}/${label}" >/dev/null 2>&1; then
    echo "既に稼働中: gui/${UID_VAL}/${label} — 何もしません"
    echo "sc を更新した後は spawner の再起動が必要です。実行中・起動待ちの仕事が無い時に次を実行してください:"
    echo "  launchctl kickstart -k gui/${UID_VAL}/${label}"
    return 0
  fi
  mkdir -p "$HOME/.local/share/wk-spawn"
  rc=0
  launchctl bootstrap "gui/${UID_VAL}" "$plist" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "bootstrap に失敗しました。画面にログインしていないユーザー(ssh や sudo -u など)では登録できないことがあります。" >&2
    echo "plist は配置済みなので、次に画面へログインした時に読み込まれます。" >&2
    echo "すぐ登録するには、ログイン済みの画面のターミナルで 'sc setup --load-agent' をやり直してください。" >&2
    return "$rc"
  fi
  echo "bootstrap しました: $plist"
}

case "$mode" in
  init)
    init_config
    export WK_LEGACY_LAUNCHAGENTS_DIR="${WK_LEGACY_LAUNCHAGENTS_DIR:-$LA_DIR}"
    LA_DIR="${SC_SETUP_RENDER_DIR:-$HOME/.config/sc/launchagents}"
    generate_plists
    echo
    echo "次の一歩:"
    if [ "${SC_SETUP_MODE:-0}" = 1 ]; then
      echo "  1. 必要に応じて sc.conf と projects.conf を設定する"
      echo "  2. 切り離した仕事を使う場合は sc setup --load-agent を実行する"
    else
      echo "  1. ./install.sh --link でコマンドをリンクする"
      echo "  2. 必要に応じて sc.conf と projects.conf を設定する"
      echo "  3. 切り離した仕事を使う場合は ./install.sh --load-agent を実行する"
    fi
    ;;
  link) link_bin "" ;;
  test-link) link_bin "-new-test" ;;
  unlink-test) unlink_test ;;
  load-agent)
    SC_SETUP_SPAWNER_ONLY=1 generate_plists
    load_agent ;;
  render-only) render_only "$render_dir" ;;
esac
