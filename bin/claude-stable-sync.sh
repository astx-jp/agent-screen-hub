#!/bin/bash
# claude-stable-sync — brew の claude を、版が変わっても同じパスに置き続ける。
#
# 目的: macOS の許可（アクセシビリティ・フルディスクアクセス）は、実行ファイルのパスで
# 記録される。brew の実体は /opt/homebrew/Caskroom/claude-code@latest/<版>/claude で、
# 版が変わるたびにパスが変わり、許可が外れる。固定パスにハードリンクを置き、
# ~/.local/bin/claude をそれに向ければ、許可の対象パスが変わらない。
#
# コピーではなくハードリンクにする理由（2026-12-09 実測）: コピーは OS の実行ポリシー
# （AppleSystemPolicy）に未承認の新規ファイルとして扱われ、起動が止まる。ハードリンクは
# brew が置いた承認済みのファイルと同じ実体を指す。同じボリュームの中でだけ作れる。
#
# Usage:
#   claude-stable-sync.sh           最新の brew 版を固定パスへ反映（変更が無ければ何もしない）
#   claude-stable-sync.sh --link    反映した上で ~/.local/bin/claude を固定パスへ向ける
#   claude-stable-sync.sh --status  現在の対応を表示（変更しない）
#
# 許可の付与は人がシステム設定で行う。このスクリプトは TCC を変更しない。
set -u

SRC_LINK="${CLAUDE_STABLE_SRC_LINK:-/opt/homebrew/bin/claude}"
DEST_DIR="${CLAUDE_STABLE_DIR:-$HOME/.local/lib/claude-stable}"
DEST="$DEST_DIR/claude"
MARK="$DEST_DIR/source-path"
BIN_LINK="${CLAUDE_STABLE_BIN_LINK:-$HOME/.local/bin/claude}"

mode="${1:-sync}"

src="$(readlink -f "$SRC_LINK" 2>/dev/null)"
cur="$(cat "$MARK" 2>/dev/null || true)"

if [ "$mode" = "--status" ]; then
  echo "source:  ${src:-<解決できない>}"
  echo "linked:  ${cur:-<未コピー>}"
  echo "dest:    $DEST"
  echo "bin:     $BIN_LINK -> $(readlink "$BIN_LINK" 2>/dev/null || echo '<リンクではない>')"
  exit 0
fi

if [ -z "$src" ] || [ ! -x "$src" ]; then
  echo "claude-stable-sync: brew の claude が見つからない ($SRC_LINK)" >&2
  exit 1
fi

# 版（実体パス）が前回と同じで、リンクも残っていれば何もしない。
if [ "$src" != "$cur" ] || [ ! -x "$DEST" ]; then
  mkdir -p "$DEST_DIR" || exit 1
  tmp="$DEST_DIR/.claude.$$"
  # 別名にリンクを作ってから rename で置換する（置換の途中で固定パスが無い時間を作らない）。
  ln "$src" "$tmp" || { echo "claude-stable-sync: ハードリンクを作れない ($src -> $tmp)" >&2; rm -f "$tmp"; exit 1; }
  # 署名が壊れたファイルを固定パスに置かない。
  if ! codesign --verify --strict "$tmp" 2>/dev/null; then
    echo "claude-stable-sync: 署名検証に失敗。反映しない ($src)" >&2
    rm -f "$tmp"; exit 1
  fi
  mv -f "$tmp" "$DEST" || { rm -f "$tmp"; exit 1; }
  printf '%s\n' "$src" > "$MARK"
  echo "claude-stable-sync: $src -> $DEST"
  # 版が変わった時（初回の作成を除く）、許可が効いているかを背景で確かめる。結果はログと通知。
  if [ -n "$cur" ] && [ -z "${CLAUDE_STABLE_NO_PROBE:-}" ]; then
    nohup "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/claude-tcc-probe.sh" >/dev/null 2>&1 &
  fi
fi

if [ "$mode" = "--link" ]; then
  if [ "$(readlink "$BIN_LINK" 2>/dev/null)" != "$DEST" ]; then
    ln -sfn "$DEST" "$BIN_LINK" || exit 1
    echo "claude-stable-sync: $BIN_LINK -> $DEST"
  fi
fi
exit 0
