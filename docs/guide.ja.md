<!-- markdownlint-disable MD013 -->

# Agent Screen Hub 利用者ガイド

Agent Screen Hub を使うと、Mac で作業中の Claude Code や Codex に「この差分は別のエージェントにレビューを頼んで」と指示できます。依頼元のエージェントが `sc` を操作し、結果を元の会話に持ち帰ります。

[概要](../README.ja.md) · [English](guide.md) · [コマンドリファレンス](commands.ja.md)

## 準備

### インストールと CLI へのログイン

macOS、GNU screen、Python 3.11 以降を使います。Mac に依頼元と依頼先の CLI を導入し、自分のアカウントでそれぞれ認証してください。依頼先には Claude Code、Codex、Antigravity CLI（agy）、Gemini CLI を選べます。Claude Code なら端末で `claude auth login`、Codex なら `codex login` を実行します。

Homebrew の tap 公開後は、Mac の端末で次を実行して導入できます。

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

手元にソースがある場合は、そこからも導入できます。Git が必要です。Codex の名前付きセッションを使う場合は、どちらの導入方法でも Python に `websockets >= 12` を追加します。[ソースからの導入](commands.ja.md#ソースから) · [Codex 用 Python の設定](commands.ja.md#codex-の名前付きセッションで使う-python)

一件の返答を待つだけなら、ここまでで依頼できます。複数の仕事をバックグラウンドに渡して後で結果を受け取る場合は、受付用の常駐プロセス（spawner）を登録します。Homebrew 版は `sc setup --load-agent`、ソース版は取得したリポジトリで `./install.sh --load-agent` を実行してください。

#### バックグラウンド実行時の CLI 設定

端末では使える CLI がバックグラウンドで見つからない場合は、常駐プロセスから CLI とその実行に必要な Node の両方に届くか確認してください。たとえば Gemini を nvm で導入した場合は、ラッパー内の `/absolute/path/to/node` を自分の Node の絶対パスに置き換え、`WK_GEMINI_BIN` にラッパーを指定します。[設定例](commands.ja.md#バックグラウンド実行時の-cli-設定)

### 別のアカウントを用意する

個人用と会社用を分けられるのは **Claude Code と Codex の名前付きセッション**です。Gemini CLI と agy はアカウントの切り替えに対応していません。アカウントごとに設定と会話履歴が分かれます。読み書きするファイルは、依頼時に選ぶプロジェクトで決まります。

普段のログインを残したまま、会社用の設定ディレクトリを作ります。Claude Code なら、次の例を端末で実行し、ブラウザで本人の会社用アカウントを選び、最後に表示されるアカウントを確認してください。

```sh
mkdir -p "$HOME/.claude-work"
CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude auth login --claudeai
CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude auth status
```

Codex なら、同じように会社用のディレクトリを指定してログインします。

```sh
mkdir -p "$HOME/.codex-work"
CODEX_HOME="$HOME/.codex-work" codex login
CODEX_HOME="$HOME/.codex-work" codex login status
```

依頼元に使用する設定ディレクトリと作業するプロジェクトを伝えてください。繰り返し使う組み合わせはプロジェクト名で登録できます。[アカウントの登録と起動先の制限](commands.ja.md#複数アカウント)

### エージェントに sc を教える

**Claude Code** には、通常操作用の `sc` と、セッション ID やロックの問題を調べる `sc-recovery` の 2 つのスキルを提供しています。プラグインは任意です。`sc` 本体を導入し、手元にソースがあれば、作業するプロジェクトの端末から同梱のプラグインを指定して Claude Code を起動できます。例のパスは取得したリポジトリの場所に合わせてください。

```sh
claude --plugin-dir /path/to/agent-screen-hub/plugins/agent-screen-hub
```

マーケットプレイス公開後は、Claude Code 2.1.275 以降の会話で次を入力して同じプラグインをインストールできます。プラグインが提供するのはスキルで、名前付きセッションの hooks は起動時に `sc new` が設定します。

```text
/plugin install agent-screen-hub --marketplace astx-jp/agent-screen-hub
```

**Codex など、Mac のシェルを使えるエージェント**には、下のコマンドリファレンスのリンクを会話に貼り、次のように頼めます。依頼元から `sc` と対象プロジェクトにアクセスできることが前提です。[コマンドリファレンス](commands.ja.md)

> この資料を読んでください。このプロジェクトで別のエージェントに仕事を頼むときは、Mac に入っている sc を使ってください。

## クイックスタート

対象のプロジェクトを Claude Code または Codex で開き、いつもの会話に次の一文を入力します。依頼先を Claude Code に替える場合は、文中の「Codex」を「Claude Code」に替えてください。

> sc で Codex に今の差分をレビューしてもらってください。ファイルは変更せず、テストが足りない箇所があれば、ファイル名と理由をこの会話で教えてください。

元の会話にレビューが返ります。指摘がなかった場合と、実行できなかった場合も区別して報告してもらえます。

## 場面ごとの頼み方

### 会社用アカウントに照会を頼む

> 会社用に登録した work-db の Claude Code セッションで、参照できるプロジェクトの件数を調べてください。共有が許可されたフォルダの db-check.md に件数だけを保存し、保存先をこの会話で教えてください。

同じ相手に続けて聞きたいときは「さっきの work-db の会話で、集計の対象期間も確認して」と頼みます。アカウントを指定したいときは名前付きセッションを使います。単発の `sc run` は通常は呼び出し元のアカウントを引き継ぎ、バックグラウンド実行では既定のアカウントを使います。[アカウント設定と実行方式](commands.ja.md#アカウントの選択と終了コード)

### クラウドでテストして Mac で続きを調べる

> GitHub に push 済みのこのブランチを、Claude Code のクラウド VM でテストしてください。失敗したケースは同じセッションで単独でも実行して、結果を教えてください。

クラウドは Claude CLI の既定のログインと push 済みのコードを使います。Mac の未コミットの変更は手元に残ります。会話とコードを引き取るときは「クラウドの作業ブランチを push してから、この Mac の専用 worktree に会話を引き取って」と頼みます。その後は手元で作業を続けます。引き取りは片方向です。

### 二つのレビューを並行して頼む

> Codex にはコードのエラー処理を、Antigravity には README の手順を確認してもらってください。どちらもファイルは変更せず、両方が終わったら、それぞれの指摘をこの会話にまとめてください。

この例では両方の CLI の認証と spawner の登録を済ませておきます。それぞれが独立した会話で作業する間、元の会話を続けられます。

### いつものアプリで定期レビューを設定する

Claude Desktop の scheduled tasks または Codex アプリの Automations で時刻と対象プロジェクトを指定し、依頼文を登録します。時刻は各アプリが管理します。実行元には CLI、認証情報、プロジェクト、ローカルの実行記録へのアクセスが必要です。

> sc で Codex に今の差分をレビューしてもらい、指摘とファイル名をまとめてください。ファイルは変更せず、5 分で終わらなければ、その旨を報告してください。

## 結果を受け取る

返答だけなら「この会話にまとめて」、ファイルが必要なら「保存先と内容を確認してからパスを教えて」と頼みます。バックグラウンドの仕事を後で確認するときは、元の会話で「さっき頼んだ二つのレビューの結果を見せて」と聞けます。依頼を受け付けた時点や、画面が入力待ちに戻った時点では、まだ成果物を確認できていないことがあります。

## 任せた会話にアプリから入る

Claude Code に調査を任せ、自分でもその会話に入りたいときは、最初に名前を付けて頼みます。

> Claude Code で「review-1」という名前の会話を開き、失敗したテストの原因を調べてもらってください。私も途中で質問したいので、会話名と Remote Control の接続リンクを教えてください。

Mac と Claude Code を起動したまま、同じアカウントの Claude アプリでリンクを開くか、会話一覧から教えてもらった名前を選びます。その会話に質問を入力すると、調査を担当している Claude に直接届きます。名前付きセッションは依頼元の会話を閉じた後も続きます。

スマートフォンから最初の依頼を出す場合は、Mac の対象プロジェクトで `claude remote-control` を起動し、表示されたリンクか QR コードで Claude アプリに接続します。そこで上の依頼文を送れます。接続中は Mac をスリープさせないでください。[Remote Control の接続手順](https://code.claude.com/docs/en/remote-control)

## 利用上の注意

- **本人のアカウントで利用します。** 自分の Mac で、各 CLI に自分でログインします。Agent Screen Hub はオープンソースで、専用アカウントやサーバー、他人の依頼を中継するサービスはありません。モデルと認証は各 CLI の提供元が扱い、その契約・利用上限・データの取り扱いが適用されます。
- **業務で使う前に確認してください。** 使用するアカウント、接続先、結果の保存先と共有先が社内規程・契約・適用される規約に沿っているか確認してください。Agent Screen Hub は適合を保証しません。[個人向け利用規約](https://www.anthropic.com/legal/consumer-terms) · [利用ポリシー](https://www.anthropic.com/legal/aup) · [Claude Code の契約とコンプライアンス](https://code.claude.com/docs/en/legal-and-compliance)
- **依頼文と結果は Mac に残ります。** セッション名と会話の対応はローカルに記録され、依頼文、生の出力、エラー、結果は `~/.local/share/wk-spawn/runs/` に保存されます。各 CLI はタスクのデータを提供元のサービスに送信することがあります。[権限と保存データ](commands.ja.md#制約とローカルデータ)
- **自動アーカイブは任意です。** Remote Control セッションの自動アーカイブは既定で無効です。有効にすると、Mac のキーチェーンにある本人の Claude Code OAuth トークンでサービスの API を直接呼びます。[手動アーカイブと自動化の設定](commands.ja.md#remote-control-の任意機能)
