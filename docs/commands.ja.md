<!-- markdownlint-disable MD013 -->

# Agent Screen Hub コマンドリファレンス

`sc` を実行するエージェントと、端末から設定・操作する人向けの資料です。

[利用者ガイド](guide.ja.md) · [概要](../README.ja.md) · [English](commands.md)

## インストール

現在の対象は **macOS** です。GNU screen、Python 3.11 以降と、利用する CLI のインストール・認証が必要です。エージェント名は `claude`、`codex`、`agy`（Antigravity CLI）、`gemini`（Gemini CLI）です。

個人の Google ログインで無料枠や Google AI Pro / Ultra を使うなら `agy`、有料の Gemini API キーを使うなら `gemini` を選びます。Gemini CLI は組織の Code Assist ライセンスや Vertex AI にも対応しています。[Gemini CLI 公式 README](https://github.com/google-gemini/gemini-cli)

### ソースから

Git も必要です。公開リポジトリを取得し、インストーラの各モードを別々に実行します。

```sh
git clone https://github.com/astx-jp/agent-screen-hub.git
cd agent-screen-hub
./install.sh
./install.sh --link
export PATH="$HOME/.local/bin:$PATH"
```

次回以降の端末でも使うには、同じ `export PATH` 行をシェルの起動設定（対話用 zsh なら `~/.zshrc`）に追加してください。
`sc` を呼ぶ Claude Code のセッションにも、この PATH が必要です。リンクは取得したリポジトリ内を参照するため、そのディレクトリは残してください。

- `./install.sh` は、未作成の設定例を `~/.config/sc/` にコピーし、確認用の launchd plist を `~/.config/sc/launchagents/` に生成します。常駐処理は登録しません。
  既存の設定は保持します。
- `./install.sh --link` は、同梱コマンドを `~/.local/bin/` にリンクします。既存の項目は `.orig` に退避しますが、その退避先がすでにある場合は置き換えを拒否します。出力を確認してください。
- `sc run --dir .` にプロジェクトの登録は不要です。`~/.config/sc/projects.conf` は、名前でプロジェクトを呼び出すための対応表です。
  Claude の実体が `~/.local/bin/claude` 以外にある場合は、`~/.config/sc/sc.conf` に `export WK_CLAUDE_BIN="/absolute/path/to/claude"` を設定してください。

端末で `sc run` の完了を待つ使い方には不要で、**`sc run --detach` には必須**の手順です。取得したリポジトリのディレクトリで spawner を登録します。

```sh
./install.sh --load-agent
```

`--load-agent` は、spawner の plist を `~/Library/LaunchAgents/` に置き、ログイン中のユーザーの launchd に登録します。sudo は不要です。
spawner は切り離した仕事の依頼を処理します。Claude Remote Control を有効にする操作ではありません。
すでに稼働中なら変更しません。

#### バックグラウンド実行時の CLI 設定

spawner の PATH は `~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin` に固定されています。
nvm などで導入した CLI は端末では使えても、`--detach` では見つからないことがあります。
`~/.config/sc/sc.conf` に各実行ファイルの絶対パスを設定してください。

```sh
export WK_CLAUDE_BIN="/absolute/path/to/claude"
export WK_CODEX_BIN="/absolute/path/to/codex"
export WK_AGY_BIN="/absolute/path/to/agy"
export WK_GEMINI_BIN="/absolute/path/to/gemini"
```

利用する CLI の項目だけ設定してください。この 4 つの環境変数は通常実行でも各 CLI の実行ファイルを指定します。

npm CLI が `#!/usr/bin/env node` を使う場合、spawner から Node も見つかる必要があります。
Node が spawner の PATH 外にある場合は、実行可能なラッパーを作り `WK_GEMINI_BIN` に指定します（両方のパスを変更してください）。

```sh
#!/bin/sh
exec /absolute/path/to/node /absolute/path/to/gemini "$@"
```

ラッパーを保存し、`chmod +x` で実行可能にして、`WK_GEMINI_BIN` にその絶対パスを設定してください。

### Homebrew

tap のリポジトリは `astx-jp/homebrew-tap` です。公開後、tap を追加して信頼してから formula をインストールします。

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

`sc setup` は確認用の plist を `~/.config/sc/launchagents` に生成します。`sc setup --load-agent` を指定したときだけ spawner を `~/Library/LaunchAgents` に置いて登録します。詳しくは[配布ガイド](release-packaging.md)を参照してください。

### Codex の名前付きセッションで使う Python

Codex の名前付きセッションには `websockets >= 12` が必要です。Python 3.11 以降で専用の仮想環境を作ります。Homebrew 版では、次の `python3` を `"$(brew --prefix python@3.13)/bin/python3.13"` に置き換えてください。

```sh
python3 -m venv "$HOME/.local/share/sc/venv"
"$HOME/.local/share/sc/venv/bin/python" -m pip install 'websockets>=12'
```

`sc` が読み込む設定ファイル（既定は `~/.config/sc/sc.conf`）に `export WK_PYTHON3="$HOME/.local/share/sc/venv/bin/python"` を設定します。セッションの起動を依頼するクライアント `sc-req` は PATH 上の `python3` を使うため、呼び出すシェルで `source "$HOME/.local/share/sc/venv/bin/activate"` を実行してください。

## sc run と sc result による実行と結果の取得

プロジェクトのディレクトリで実行します。次は、ファイルを変更せずに Codex にレビューを頼む例です。

```sh
sc run codex --dir . - <<'TASK'
このプロジェクトのエラー処理をレビューし、具体的な問題とファイルの場所を報告してください。ファイルは変更しないでください。
TASK
```

`sc run` は標準入力（`-`）または `--prompt-file FILE` から依頼文を読み、JSON オブジェクトを 1 個返します。結果には `id`、`agent`、`status`、`result`、`structured`、`session_id` が含まれます。最終テキストは `result` に入ります。使う前に `status` とコマンドの終了コードを確認してください。

`--timeout 秒数` で実行時間の上限を指定できます（既定 1,800 秒）。`--model 名前` は選んだ CLI にモデルを渡します。構造化した出力には JSON Schema ファイルを `--schema FILE` で指定します。Gemini にはスキーマを依頼文として渡し、返答を JSON として読みますが、スキーマとの一致は検証しません。

### アカウントの選択と終了コード

`sc run` は呼び出し元と同じアカウントで動きます（`CLAUDE_CONFIG_DIR`・`CODEX_HOME` を引き継ぎます）。`--detach` を付けると既定のアカウントで動きます。アカウントを選ぶオプションはなく、`projects.conf` のアカウント設定も使いません。

完了時の状態は `ok`、`error`、`timeout`、`limit`、`interrupted` です。`sc run` の終了コードは成功が 0、失敗・中断が 1、起動上限が 3、タイムアウトが 124 です。`sc result` は全件が `ok` のときだけ 0、それ以外は実行中も含め 1 を返します。

### 通常実行の動作確認

プロジェクトで Codex に固定の返答を依頼し、最長 2 分待ちます。Claude Code を使う場合は `sc run claude` に置き換えます。

```sh
sc run codex --dir . --timeout 120 - <<'TASK'
「sc is ready」と返してください。ファイルは変更しないでください。
TASK
```

成功すると `status` は `ok` になり、`result` に返答が入ります。この確認に spawner の常駐は不要です。

### 並行レビューの回収

先に `tasks/code-review.txt` と `tasks/docs-review.txt` にレビューの依頼文を用意します。次の起動コマンドはすぐに実行 ID を返し、spawner がそれぞれの仕事を独立して実行します。`--detach` には `sc run` に対応した spawner の常駐が必要です。

```sh
codex_id=$(sc run codex --dir . --prompt-file tasks/code-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
agy_id=$(sc run agy --dir . --prompt-file tasks/docs-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
sc result "$codex_id" "$agy_id" --wait 300
```

`sc result` は JSON 配列を返します。未完了の仕事は `status: "running"` なので、後で再び呼んで結果を回収します。依頼の受付（`queued`）や spawner の起動成功は、仕事の完了を意味しません。回答のまとめ方は呼び出し元が決めます。各社の会話は独立しています。

## 複数アカウント

普段の Claude Code のログイン先が `~/.claude` なら、そのまま使い、本人の会社用アカウントには別の設定ディレクトリを用意します。`--config-dir` または `projects.conf` の第 4 フィールドは Codex にも使えます。設定と会話履歴は設定ディレクトリごとに分かれます。作業対象のファイルは起動先のプロジェクトで決まります。業務で接続する前に [利用上の注意](../README.ja.md#利用上の注意) を確認してください。

1. 端末で会社用の設定ディレクトリを作り、公式の Claude CLI でログインします。ブラウザでは会社用アカウントを選び、続けて `auth status` に表示されるアカウントを確認します。

   ```sh
   WORK_CLAUDE_CONFIG_DIR="$HOME/.claude-work"
   mkdir -p "$WORK_CLAUDE_CONFIG_DIR"
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth login --claudeai
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth status
   ```

2. 会社のプロジェクトに移動し、その設定で Claude の名前付きセッションを起動します。末尾の `.` は作業対象のプロジェクトを指定します。

   ```sh
   sc new db-check-1 --config-dir "$WORK_CLAUDE_CONFIG_DIR" .
   ```

3. 名前で同じ設定を呼び出すには、`~/.config/sc/projects.conf` に次の形式で 1 行追加します。2 つの絶対パスは自分の環境に合わせて書き換えてください。第 4 フィールドが Claude の設定ディレクトリです。設定ディレクトリを指定した場合だけ、任意の第 5 フィールドで起動先を制限できます。絶対パスを構成するディレクトリ名のいずれかが、カンマ区切りのシェルパターン（glob）のいずれかに一致する必要があります。この例では、起動先のパスに `work-db` という名前のディレクトリが含まれる場合に起動できます。

   ```text
   work-db|/path/to/work-db|claude|/path/to/.claude-work|work-db
   ```

   `sc new work-db` でこの登録を使えます。普段のアカウントを使うときは、設定ディレクトリを登録していない名前で、`--config-dir` を省いて起動します。

Codex は、指定するディレクトリを `CODEX_HOME` に設定して別途ログインしたうえで、
`sc new NAME --agent codex --config-dir DIRECTORY PROJECT` を実行します。再開時も同じディレクトリを使います。

Gemini CLI と `agy` では、`--config-dir` の直接指定はエラーになります。`projects.conf` の第 4 フィールドに設定ディレクトリがある場合は、警告を出して設定を無視し、既定のアカウントを使います。再起動・再開時は警告を出し、起動時のアカウントを使います。Gemini CLI は、保存した API キーをキーチェーンの固定の項目に置くため、ディレクトリを分けてもアカウントは分かれません。`agy` には、認証情報の置き場所を切り替える公式の手段がありません。

Claude と Codex の再起動・再開時に、`projects.conf` の空でない設定ディレクトリが起動時の記録と異なる場合は、警告を出して記録済みのアカウントを使います。

## クラウドセッション

クラウドセッションは Claude CLI の既定のログインを使います。`sc cloud` には `--config-dir` の指定はありません。

`origin` が GitHub を指すリポジトリで、テストしたいブランチを push してから依頼します。Claude Code のクラウド VM は push 済みのコードを使います。Mac 上の未コミットの変更は手元に残ります。

```sh
sc cloud new test-1 'テストを実行して、失敗したケースを報告してください'
sc cloud ls
sc cloud send test-1 '失敗したケースを単独で再実行してください'
```

`sc cloud ls` で、この Mac に記録されたセッションの名前と URL を確認できます。追加の指示は同じ名前で送ります。手元で続けるには `sc cloud pull test-1` を実行します。元のリポジトリの隣に専用の Git worktree を作り、そこでローカルの名前付き Claude セッションを起動して会話を引き継ぎます。コードの変更も引き取るには、pull の前にクラウド側で作業ブランチを push するよう頼んでください。引き取りは片方向で、その後のローカル作業はクラウドセッションに同期されません。

## 名前付きセッションで会話を続ける

この Codex の例では、先に[名前付きセッション用の Python](#codex-の名前付きセッションで使う-python) を設定します。その後、名前付きセッションを作り、追加の指示を送ります。

```sh
sc new review-1 --agent codex .
sc cmd review-1 "エラー処理をレビューしてください。ファイルは変更しないでください。" --wait 30
sc status review-1 --json
sc capture review-1
sc attach review-1
sc kill review-1
sc restart review-1
```

末尾に番号を指定した `review-1` はそのままの名前を使います。`review` のような基本名は自動で採番します。Claude Code・Antigravity・Gemini のセッションは GNU screen、Codex はネイティブの app-server daemon を使います。`sc restart` は、その名前に記録した同じエージェントの会話を再開します。

`sc status` はセッションの状態を観察します。idle になったことや `sc cmd --wait` の時間が過ぎたことだけでは、仕事の成功を証明できません。回答と成果物を確認してください。JSON で完了結果を受け取りたいときは `sc run` / `sc result` を使います。

Claude Code の名前付きセッションでは `sc url NAME` で Remote Control のリンクを取得できます。取得できたリンクと会話名を依頼元に返してください。

## いつものアプリから定期実行する

**Claude Desktop の scheduled tasks** または **Codex アプリの Automations** から `sc run` を呼びます。時刻の管理は各社アプリに任せます。Agent Screen Hub 自体にスケジューラはありません。

たとえば、プロジェクトを作業ディレクトリにしたタスクをアプリで作り、次のように指示します。

> `sc run codex --dir . --prompt-file tasks/code-review.txt --timeout 300` を実行してください。
> JSON の状態を確認し、指摘とファイルの場所をまとめてください。ファイルは変更しないでください。

アプリから `sc` と各社 CLI を実行でき、プロジェクト・認証情報・ローカルの実行記録にアクセスできる必要があります。

## Remote Control の任意機能

### 終了したセッションをアーカイブする

手動でアーカイブするには、[Claude Code のウェブ画面](https://claude.ai/code) のサイドバーで対象セッションの **⋯ → Archive** を選びます。候補の一覧だけ見るには `sc rc-archive` を実行します。このコマンドはローカルの記録だけを読みます。

自動アーカイブは既定で無効です。有効にするには、`sc` を実行するシェルで `export WK_RC_ARCHIVE=1` を設定します。この設定で `sc kill` や `sc archive --apply` を実行すると、対象となる Remote Control セッションもアーカイブします。アーカイブに失敗しても両コマンドの結果は変わりません。`sc kill` はアーカイブを最長 25 秒待ちます。次の 2 つのコマンドもこの設定で有効になり、macOS のキーチェーンにある本人の Claude Code OAuth アクセストークンで Claude のサービス API を直接呼びます。

- `sc rc-archive --check-remote` は、候補のリモート側の状態を照会します。
- `sc rc-archive --apply` は、条件を満たすセッションをアーカイブします。

定期実行には stale-sweep 用 LaunchAgent を個別に登録します。読み込み時と以降 15 分ごとに `sc stale --probe --apply` を実行し、`WK_RC_ARCHIVE=1` を設定すると続けて `sc rc-archive --apply` を実行します。

1. `~/.config/sc/launchagents/` に生成された `com.<ユーザー名>.sc-stale-sweep.plist` を確認します。
2. `mkdir -p` で `~/Library/LaunchAgents/` とログ用の `~/.local/state/wk-stale-sweep/` を作ります。`~/Library/LaunchAgents/` に同名の plist がなければ、そこにコピーします。配置先の plist を開き、`EnvironmentVariables` 辞書内の `<key>WK_RC_ARCHIVE</key>` に `<string>1</string>` を設定します。
3. Mac にログインしたユーザーの端末で、配置先ファイルの絶対パスを変数 `plist` に設定します。すでに登録済みなら `launchctl bootout "gui/$(id -u)" "$plist"` で登録を解除し、続いて `launchctl bootstrap "gui/$(id -u)" "$plist"` で登録します。初回は登録だけを行います。

## MCP サーバー

`sc-mcp` を使うと、MCP クライアントから Agent Screen Hub のセッションを操作できます。クライアントが起動するか、利用者が明示的に実行・登録したときにだけ動きます。起動するプロセスの `PATH` に `uv` を用意してください。初回起動時に依存パッケージを取得します。ソース版では `./install.sh --link`、MCP サーバー同梱の Homebrew 版では通常のインストールで `sc-mcp` を使えます。

| ツール | 操作 |
| --- | --- |
| `wk_guide` | 接続時に渡される使い方と操作上の決まりを読む |
| `wk_status` | `sc status --json` で状態を確認する。`brief=false` で全項目を取得する |
| `wk_ls` | `sc ls` で一覧を表示する |
| `wk_capture` | `sc capture` で画面のテキストを取得する |
| `wk_cmd` | `sc cmd` で文やスラッシュコマンドを送る |
| `wk_select` | `sc select` で利用者が指定した選択肢を押す |
| `wk_new` | `sc-req` で名前付きセッションを起動する。`prompt` で初回指示も送れる |
| `wk_kill` | `sc kill` でセッションを終了する。`sc restart` で再開できる |

### 同じ Mac から使う

stdio 対応のクライアントでは、コマンドに `sc-mcp` の絶対パス、引数に `stdio` を指定します。信頼できるローカルのクライアント向けで、トークンも待受ポートも不要です。

Streamable HTTP を使う場合は、次のコマンドを実行し、`http://127.0.0.1:8765/mcp` に接続します。

```sh
sc-mcp init-token
sc-mcp serve
```

トークンファイルの既定は `~/.config/sc/mcp-token` です。`WK_CONF_DIR` を指定している場合はそのディレクトリ内の `mcp-token`、別の絶対パスを使う場合は `WK_MCP_TOKEN_FILE` を指定します。`init-token` は権限 `600` でファイルを作成し、既存ファイルを保持します。値は表示しません。クライアントに `Authorization: Bearer <token>` を設定します。

### tailnet 内から使う

`sc-mcp` はループバックで待ち受けます。サーバーの `WK_MCP_ALLOWED_HOSTS` に Mac に割り当てられた HTTPS URL のホスト名だけを指定し、Mac で `tailscale serve 8765` を実行します。クライアントには、表示された HTTPS URL に `/mcp` を付けた接続先と Bearer トークンを設定します。[Tailscale Serve の設定](https://tailscale.com/docs/features/tailscale-serve)

### tailnet 外のクラウドクライアントから使う

Muse のように公開 URL が必要で Bearer ヘッダーに対応する信頼できるクライアントには、Tailscale Funnel で HTTPS を同じループバックポートに転送できます。サーバーの `WK_MCP_ALLOWED_HOSTS` に Funnel のホスト名を指定し、`tailscale funnel 8765` を実行します。接続先は表示された HTTPS URL に `/mcp` を付けたものです。インターネットから接続できるため、公開が必要な間だけ有効にしてください。[Tailscale Funnel の設定](https://tailscale.com/docs/features/tailscale-funnel)

トークンはクライアントの秘密情報として管理してください。トークンの保有者はセッションを読み取り、Mac 上であなたのアカウントで動くエージェントに指示できます。操作の監査ログは `~/.local/state/wk-mcp/audit.log` に記録されます（新規作成時の権限は `600`）。セッション名やディレクトリなどが残り、送信文と初回指示は文字数だけが記録されます。認証失敗は件数を数え、最大で 60 秒に 1 回記録します。

### HTTP サーバーを任意で常駐させる

`sc-mcp init-token` を実行してから、ソース版では取得したリポジトリで `./install.sh --render-only DIR` を実行します。`DIR` には一時ディレクトリを指定します。Homebrew 版では `hub_dir="$(brew --prefix agent-screen-hub)/libexec"` とし、`WK_INSTALL_BIN_DIR="$hub_dir/bin" bash "$hub_dir/install.sh" --render-only DIR` を実行します。

生成された `com.<ユーザー名>.sc-mcp.plist` を確認します。独自のトークンファイルを使う場合は `EnvironmentVariables.WK_MCP_TOKEN_FILE` にその絶対パスを、HTTPS 転送を使う場合は `EnvironmentVariables.WK_MCP_ALLOWED_HOSTS` にホスト名を指定します。plist の `PATH` から `uv` を起動できることを確認し、plist を `~/Library/LaunchAgents` にコピーします。配置先の絶対パスを変数 `plist` に設定し、`launchctl bootstrap "gui/$(id -u)" "$plist"` で登録します。既に MCP 用 LaunchAgent が稼働していれば、そのジョブを引き続き使ってください。1 つのポートにつき 1 つのジョブを使います。

入力の拒否、コマンドの失敗、時間切れは MCP エラー（`isError`）として返ります。同じセッションへの `wk_cmd`、`wk_select`、`wk_kill` は順に処理されます。

## 制約とローカルデータ

`CODEX_SANDBOX` がある場合、`sc new`・`sc run`・`sc-req` はローカルの状態ディレクトリへの書き込みを事前確認します。拒否された場合は呼び出し元の sandbox 外で実行するか、Codex の `sandbox_workspace_write.writable_roots` を設定してください。この確認は screen やソケットへのアクセスを保証しません。`sc new --agent codex --auto` が設定するのは新しく起動する Codex セッションの sandbox だけです。

- 現在は macOS 専用です。Linux は今後対応する予定です。
- Agent Screen Hub 専用のアカウントは不要ですが、各ベンダーの CLI をそれぞれ導入・認証する必要があります。
- Gemini の画面なし実行（`sc run gemini`）には、Gemini CLI の認証方法の設定が必要です。たとえば `GEMINI_API_KEY` などの環境変数、または `~/.gemini/settings.json` で設定します。
- Gemini の対話セッション（`sc new <名前> --agent gemini`）では、認証方法の選択も必要です。環境変数だけでは Gemini CLI が認証方法の選択画面で止まり、`sc new` が時間切れになります。API キーを使う場合は、`~/.gemini/settings.json` に `{"security": {"auth": {"selectedType": "gemini-api-key"}}}` を書きます。
- 権限は CLI ごとに異なります。`sc new --agent codex` の既定は workspace-write で、`--auto` は danger-full-access に変わります。`sc run codex` の既定は read-only で、`--auto` は workspace-write に変わります。`sc run gemini` の既定は plan モードで、`--auto` は yolo モードです。`sc new --agent gemini` は既定の権限モードを Gemini に任せ、`--auto` は yolo モードです。Claude・Antigravity の `--auto` は権限確認を省略します。
- 切り離した仕事には、対応版の spawner の常駐が必要です。古い spawner は実行依頼を拒否することがあります。
- 依頼文・生の出力・エラー・結果は `~/.local/share/wk-spawn/runs/` に保存します。ローカルに記録することは、各社 CLI がタスクのデータをサービスへ送信しないという意味ではありません。

## Claude Code 単体に何が加わるか

Claude Code は、すでに[サブエージェントによる並列委任](https://code.claude.com/docs/en/sub-agents)ができます。シェルから他社の CLI を呼ぶこともでき、公式の [Codex プラグイン](https://github.com/openai/codex-plugin-cc)も Claude Code からのレビュー・委任に対応しています。

| 仕事 | Claude Code 単体 | Agent Screen Hub を加えると |
| --- | --- | --- |
| 本人の個人用・会社用アカウントを使い分ける | 起動時に Claude の設定ディレクトリを選ぶ | [プロジェクト名に使うアカウントを登録する](#複数アカウント) |
| クラウドの仕事を Mac で続ける | Claude Code でクラウドセッションを起動し、手元で再開する | [名前で追加の指示を送り、専用 worktree に会話を引き取る](#クラウドセッション) |
| Claude に仕事を並行して任せる | サブエージェントや Agent Teams で、依頼元のセッションの中で分担する | [仕事ごとに独立したセッションを名前で起動する。依頼元を閉じても残り、Claude アプリから名前で入って続けられる](#名前付きセッションで会話を続ける) |
| 他社 CLI への仕事の依頼 | 各 CLI を呼び、出力を扱う | `sc run` で呼び出し、共通の JSON で結果を受け取る |
| 他社 CLI に渡した仕事の結果を後で回収 | 実行の追跡と結果の保存を組み立てる | 切り離した仕事を実行 ID と `sc result` で回収する |

たとえば、いつもの Claude Code の会話からコードとドキュメントの独立したレビューを依頼し、両方の結果を読んで回答を直せます。会話の場所を移す必要はありません。Codex を含め、ローカルの `sc` コマンドを実行する権限があるエージェントは、同じ手順を使えます。呼び出し元アプリのシェル実行権限と sandbox の制限は適用されます。

## ライセンス

[MIT](../LICENSE)。Copyright (c) 2026 astx-jp.
