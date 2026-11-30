<!-- markdownlint-disable MD013 -->

# agent-screen-hub

`sc` は、AI エージェント（Claude Code・Codex・Antigravity・Gemini CLI）を Mac 上の名前付き端末セッションで立ち上げ、操作するための macOS 用 CLI です。

[English](README.md) | [クイックスタート](#クイックスタート) | [インストール](#インストール) | [GitHub](https://github.com/astx-jp/agent-screen-hub)

会話の途中で「この調査は別の会話でやって」と頼むと、Claude は `sc` でプロジェクトを選び、名前付きの Claude Code セッションを Mac に立ち上げて、最初の指示を渡します。元の会話はそのまま続き、切り出した会話にはいつもの Claude アプリから名前で入れます。Codex・Antigravity のセッションも同じように立ち上げられ、他社の CLI に 1 回だけ仕事を頼んで JSON で受け取る `sc run` もあります。`sc` は、これを支える macOS 用 CLI の部品です。

以下の Homebrew またはソースからの手順でインストールしてください。skills プラグインは未公開です。Linux 対応は今後の予定です。

## Claude Code 単体に何が加わるか

Claude Code は、すでに[サブエージェントによる並列委任](https://code.claude.com/docs/en/sub-agents)ができます。シェルから他社の CLI を呼ぶこともでき、OpenAI の公式 [Codex プラグイン](https://github.com/openai/codex-plugin-cc)も Claude Code からのレビュー・委任に対応しています。

| 仕事 | Claude Code 単体 | sc を加えると |
| --- | --- | --- |
| Claude のエージェントによる並列作業 | 標準機能でできる | これだけなら追加ツールは不要 |
| 他社 CLI への仕事の依頼 | 各 CLI を呼び、出力を扱う | `sc run` で呼び出し、共通の JSON で結果を受け取る |
| 他社 CLI に渡した仕事の結果を後で回収 | 実行の追跡と結果の保存を組み立てる | 切り離した仕事を実行 ID と `sc result` で回収する |

たとえば、いつもの Claude Code の会話からコードとドキュメントの独立したレビューを依頼し、両方の結果を読んで回答を直せます。会話の場所を移す必要はありません。Codex を含め、ローカルの `sc` コマンドを実行する権限があるエージェントは、同じ手順を使えます。呼び出し元アプリのシェル実行権限と sandbox の制限は適用されます。

`CODEX_SANDBOX` がある場合、`sc new`・`sc run`・`sc-req` は sc の状態ディレクトリへの書き込みを事前確認します。拒否された場合は呼び出し元の sandbox 外で実行するか、Codex の `sandbox_workspace_write.writable_roots` を設定してください。この確認は screen やソケットへのアクセスを保証しません。`sc new --agent codex --auto` が変更するのは子の sandbox です。

## クイックスタート

1. **Mac に sc を入れる。** [ソースから](#ソースから)の手順を実行してください。最初のお試しには Codex CLI の導入・認証が必要です。
   ステップ 3 のアプリからの依頼には、Claude Code と Antigravity CLI の導入・認証も必要です。

2. **端末で仕事を 1 回頼む。** 試したいプロジェクトのディレクトリに移動して実行します。

   ```sh
   sc run codex --dir . --timeout 120 - <<'TASK'
   「sc is ready」と返してください。ファイルは変更しないでください。
   TASK
   ```

   spawner の常駐なしで完了まで待ちます。JSON の `"status": "ok"` と、`result` に入った返答を確認してください。

3. **いつもの Claude アプリで頼む。** Claude が `--detach` を使えるよう、先に[ソースから](#ソースから)の任意手順で spawner を登録します。
   次に、プロジェクトのディレクトリで Claude Code を起動します。

   ```sh
   claude remote-control
   ```

   表示された接続リンクや QR コードから、Claude アプリでそのセッションを開きます。
   Mac を起動したままスリープさせず、Claude Code も動かしておきます。[Remote Control の利用条件・接続手順](https://code.claude.com/docs/en/remote-control)も確認してください。
   アプリの接続先は、sc を実行できる Mac 上の Claude Code です。たとえば次のように頼みます。

   > `sc run --detach` で、Codex にこのプロジェクトのコードレビュー、Antigravity（`agy`）に README の確認を並行して頼んでください。
   > `sc result` で両方の JSON を回収し、状態を確認して、指摘をこの会話にまとめてください。ファイルは変更しないでください。

## データとアカウント

実行記録とセッションの対応は、利用者の Mac に保存されます。sc はオープンソースで、専用のアカウントやサーバーはありません。モデル・認証・各エージェントの機能は各ベンダーが提供し、各ベンダーの契約・利用上限・データの取り扱いは引き続き適用されます。

## インストール

現在の対象は **macOS** です。GNU screen、Python 3.11 以降と、利用する CLI のインストール・認証が必要です。エージェント名は `claude`、`codex`、`agy`（Antigravity CLI）、`gemini`（Gemini CLI）です。Codex の継続セッションには Python の `websockets >= 12` も必要です。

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
sc を呼ぶ Claude Code のセッションにも、この PATH が必要です。リンクは取得したリポジトリ内を参照するため、そのディレクトリは残してください。

- `./install.sh` は、未作成の設定例を `~/.config/wk/` と `~/.config/sc/sc.conf` にコピーし、確認用の launchd plist を `~/.config/sc/launchagents/` に生成します。常駐処理は登録しません。
  既存の設定は保持します。旧設定 `~/.config/wk/wk.conf` だけがある場合は、引き続きそれを使います。
- `./install.sh --link` は、同梱コマンドを `~/.local/bin/` にリンクします。既存の項目は `.orig` に退避しますが、その退避先がすでにある場合は置き換えを拒否します。出力を確認してください。
- `sc run --dir .` にプロジェクトの登録は不要です。`~/.config/wk/projects.conf` は、名前でプロジェクトを呼び出すための対応表です。
  Claude の実体が `~/.local/bin/claude` 以外にある場合は、`~/.config/sc/sc.conf`（旧設定を利用中ならそちら）に `export WK_CLAUDE_BIN="/absolute/path/to/claude"` を設定してください。

端末のお試しには任意、**`sc run --detach` には必須**の手順です。取得したリポジトリのディレクトリで spawner を登録します。

```sh
mkdir -p "$HOME/.local/share/wk-spawn"
./install.sh --load-agent
```

`--load-agent` は、spawner の plist を `~/Library/LaunchAgents/` に置き、ログイン中のユーザーの launchd に登録します。sudo は不要です。
spawner は切り離した仕事の依頼を処理します。Claude Remote Control を有効にする操作ではありません。
すでに稼働中なら変更しません。旧 spawner との競合が表示されたら、案内に従って解消してから切り離した仕事を使ってください。

spawner の PATH は `~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin` に固定されています。
nvm などで導入した CLI は端末では使えても、`--detach` では見つからないことがあります。
`~/.config/sc/sc.conf` に各実行ファイルの絶対パスを設定してください。

```sh
export WK_CODEX_BIN="/absolute/path/to/codex"
export WK_AGY_BIN="/absolute/path/to/agy"
export WK_GEMINI_BIN="/absolute/path/to/gemini"
```

`WK_GEMINI_BIN` は通常の実行でも Gemini の実行ファイルを指定します。

npm CLI が `#!/usr/bin/env node` を使う場合、spawner から Node も見つかる必要があります。
Node が spawner の PATH 外にある場合は、実行可能なラッパーを作り `WK_GEMINI_BIN` に指定します（両方のパスを変更してください）。

```sh
#!/bin/sh
exec /absolute/path/to/node /absolute/path/to/gemini "$@"
```

ラッパーを保存し、`chmod +x` で実行可能にして、`WK_GEMINI_BIN` にその絶対パスを設定してください。

### Homebrew

tap のリポジトリは `astx-jp/homebrew-tap` です。今の Homebrew は、公式以外の tap の formula を `brew trust` で信頼するまで読み込みません。

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

`sc setup` は確認用の plist を `~/.config/sc/launchagents` に生成します。`sc setup --load-agent` を指定したときだけ spawner を `~/Library/LaunchAgents` に置いて登録します。これらは公開後の手順です。詳しくは[配布ガイド](docs/release-packaging.md)を参照してください。

### Claude Code プラグイン（予定）

プラグインは未公開です。公開後は Homebrew などで sc を別途導入し、Claude Code で次を実行します。

```text
/plugin install agent-screen-hub --marketplace astx-jp/agent-screen-hub
```

プラグインは skills のみを提供し、セッション用の hooks は sc が起動時に注入します。

コマンド名は `sc` です。`wk` は互換の別名として残ります。

## 仕事を渡して結果を受け取る

プロジェクトのディレクトリで実行します。次は、ファイルを変更せずに Codex にレビューを頼む例です。

```sh
sc run codex --dir . - <<'TASK'
このプロジェクトのエラー処理をレビューし、具体的な問題とファイルの場所を報告してください。ファイルは変更しないでください。
TASK
```

`sc run` は標準入力（`-`）または `--prompt-file FILE` から依頼文を読み、JSON オブジェクトを 1 個返します。結果には `id`、`agent`、`status`、`result`、`structured`、`session_id` が含まれます。最終テキストは `result` に入ります。使う前に `status` とコマンドの終了コードを確認してください。

`--timeout 秒数` で実行時間の上限を指定できます（既定 1,800 秒）。`--model 名前` は選んだ CLI にモデルを渡します。構造化した出力には JSON Schema ファイルを `--schema FILE` で指定します。Gemini にはスキーマを依頼文として渡し、返答を JSON として読みますが、スキーマとの一致は検証しません。

### 2 社に並行してレビューを頼む

先に `tasks/code-review.txt` と `tasks/docs-review.txt` にレビューの依頼文を用意します。次の起動コマンドはすぐに実行 ID を返し、spawner がそれぞれの仕事を独立して実行します。`--detach` には `sc run` に対応した sc spawner の常駐が必要です。

```sh
codex_id=$(sc run codex --dir . --prompt-file tasks/code-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
agy_id=$(sc run agy --dir . --prompt-file tasks/docs-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
sc result "$codex_id" "$agy_id" --wait 300
```

`sc result` は JSON 配列を返します。未完了の仕事は `status: "running"` なので、後で再び呼んで結果を回収します。依頼の受付（`queued`）や spawner の起動成功は、仕事の完了を意味しません。回答のまとめ方は呼び出し元が決めます。sc がベンダー間の会話を統合するわけではありません。

完了時の状態は `ok`、`error`、`timeout`、`limit`、`interrupted` です。`sc run` の終了コードは成功が 0、失敗・中断が 1、起動上限が 3、タイムアウトが 124 です。`sc result` は全件が `ok` のときだけ 0、それ以外は実行中も含め 1 を返します。

## 名前付きセッションで会話を続ける

継続する会話には、名前付きセッションを作り、追加の指示を送ります。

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

## いつものアプリから定期実行する

**Claude Desktop の scheduled tasks** または **Codex アプリの Automations** から `sc run` を呼びます。時刻の管理は各社アプリに任せます。sc 自体にスケジューラはありません。

たとえば、プロジェクトを作業ディレクトリにしたタスクをアプリで作り、次のように指示します。

> `sc run codex --dir . --prompt-file tasks/code-review.txt --timeout 300` を実行してください。
> JSON の状態を確認し、指摘とファイルの場所をまとめてください。ファイルは変更しないでください。

アプリから sc と各社 CLI を実行でき、プロジェクト・認証情報・sc のローカル記録にアクセスできる必要があります。

## 制約とローカルデータ

- 現在は macOS 専用です。Linux は今後対応する予定です。
- sc 専用のアカウントは不要ですが、各ベンダーの CLI をそれぞれ導入・認証する必要があります。
- Gemini の画面なし実行（`sc run gemini`）には、Gemini CLI の認証方法の設定が必要です。たとえば `GEMINI_API_KEY` などの環境変数、または `~/.gemini/settings.json` で設定します。
- Gemini の対話セッション（`sc new <名前> --agent gemini`）では、認証方法の選択も必要です。環境変数だけでは Gemini CLI が認証方法の選択画面で止まり、`sc new` が時間切れになります。API キーを使う場合は、`~/.gemini/settings.json` に `{"security": {"auth": {"selectedType": "gemini-api-key"}}}` を書きます。
- 権限は CLI ごとに異なります。`sc new --agent codex` の既定は workspace-write で、`--auto` は danger-full-access に変わります。`sc run codex` の既定は read-only で、`--auto` は workspace-write に変わります。`sc run gemini` の既定は plan モードで、`--auto` は yolo モードです。`sc new --agent gemini` は既定の権限モードを Gemini に任せ、`--auto` は yolo モードです。Claude・Antigravity の `--auto` は権限確認を省略します。
- 切り離した仕事には、対応版の spawner の常駐が必要です。古い spawner は実行依頼を拒否することがあります。
- 依頼文・生の出力・エラー・結果は `~/.local/share/wk-spawn/runs/` に保存します。ローカルに記録することは、各社 CLI がタスクのデータをサービスへ送信しないという意味ではありません。

## ライセンス

[MIT](LICENSE)。Copyright (c) 2026 astx-jp.
