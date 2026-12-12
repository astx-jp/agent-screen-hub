# claude の固定パス（macOS の許可を版更新で外さない）

## 問題

macOS のアクセシビリティ・フルディスクアクセスは、実行ファイルのパスごとに記録される。
brew の claude は `/opt/homebrew/Caskroom/claude-code@latest/<版>/claude` に入り、版が上がるたびに
パスが変わる。そのたびに許可が外れ、システム設定で付け直しが要った（2026-12-09、Chrome の再起動時に発覚）。

## 仕組み

- `bin/claude-stable-sync.sh` が、brew の実体への**ハードリンク**を `~/.local/lib/claude-stable/claude` に置く。
- `~/.local/bin/claude` がこのパスを指す（`claude-stable-sync.sh --link`）。
- `sc`（`wk` 互換名を含む）と `claude-remote-host.sh`（常駐の起動時）が同期を呼ぶ。版が変わっていなければ何もしない。
- 許可を付けるのは、この固定パスに対して 1 回だけ。保存される指定要件は
  `identifier "com.anthropic.claude-code"` と Anthropic の Team ID（`Q6L2SF6YDW`）で、版にもパスにも
  依存しない。同じ署名の新しい版が同じパスに来れば、許可に一致する。

## コピーではなくハードリンクにする理由

同じ内容のコピーは、OS の実行ポリシー（AppleSystemPolicy）に未承認の新規ファイルとして扱われ、
起動が止まる（2026-12-09 実測。ログに `ASP: Security policy would not allow process`、画面に
「インターネットからダウンロードされたアプリケーションです。開いてもよろしいですか?」）。
ハードリンクは brew が置いた同じファイルを指すので、この影響を受けない。同じボリュームの中でだけ作れる。

## 許可を付ける（初回の 1 回）

システム設定の「アクセシビリティ」と「フルディスクアクセス」で「＋」を押し、Cmd+Shift+G で
`~/.local/lib/claude-stable/claude` を入れる。付いたかは次で読める。

    sqlite3 -readonly "/Library/Application Support/com.apple.TCC/TCC.db" \
      "select service,auth_value from access where client like '%claude-stable%';"

## 確認していないこと

- 版が実際に上がった後も許可が残るか。2026-12-09 時点の Caskroom の 3 つの版ディレクトリは同じファイル
  （同じ inode）で、別の版の実体が無く、実測できなかった。版が上がって同期スクリプトが固定パスを差し替えると、
  `bin/claude-tcc-probe.sh` が自動で動く。固定パスの claude を一時的な LaunchAgent で起動し、保護された
  フォルダ（`~/Library/Application Support/Google/Chrome`）の項目数を読めるかを調べる（モデルを 1 回呼ぶ）。
  結果は `~/.local/share/claude-remote-control/claude-tcc-probe.log` に 1 行で残り、失敗なら macOS の通知が出る。
  手動で試すときは `bin/claude-tcc-probe.sh` を実行する（2026-12-09 に 2.1.334 で `OK` を確認済み）。
- 版が上がった直後の最初の起動で、OS が「インターネットからダウンロードされたアプリケーションです。
  開いてもよろしいですか?」を出して止まる可能性がある（334 で出た）。この場合、起動試験は待ち時間切れで通知が出る。
- 常駐（`claude-remote-host.sh`）は、再起動するまで従来のパスで動く。再起動すると固定パスになる。
