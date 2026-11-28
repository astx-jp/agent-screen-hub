# 保存履歴のリプレイと実行比較

エージェントの実行履歴を観測し、リプレイするための機能を提供する。保存済み・実行中ログを明示的に選び、収集・秘匿化 → 共通履歴 → 状態再構成 → 時間軸・根拠表示までをローカルで完結させる。Python 3 標準ライブラリのみを使用する。

閲覧中にモデル、ツール、シェル、ネットワークを呼び出す経路はない。元ログは読み取り専用で開く。既存 `bin/`・`hooks/` とフック設定は変更せず、ログ取得フック・常駐サービスを新設しない。ライブ追従は明示起動したCLI内だけで行う。

## 使い方

repo のルートから実行する。対象プロジェクトの保存済みファイルを自分で選び、ファイル単位で収集を許可する。全プロジェクトの自動探索・一括取り込みは行わない。以下の `/path/to/` は利用環境に合わせて置き換える。

```sh
python3 -m replay collect /path/to/session.jsonl --output /path/to/history.json
python3 -m replay show /path/to/history.json --at 20
python3 -m replay show /path/to/history.json --at 20 --format html --output /path/to/report.html
python3 -m replay evidence /path/to/history.json --at 20 --source /path/to/session.jsonl
```

`--at N` は共通履歴のイベント位置（1始まり、当該イベントを含む）。0 は開始前、省略時は末尾。収集失敗で隔離された元行や本文ブロックにより、位置と元ログの行番号は一致しない。HTMLはこの位置の状態と全時間軸を示し、状態の根拠リンクから該当イベントを開ける。任意時点の状態選択はCLIで行う。`show` は従来の静止表示を維持する。段階4の区間再生コントロールと映像出力は別コマンドにする。

本文・ツール入出力は既定で **収集しない**。許可したファイルだけ、明示的に収集範囲を拡大できる。

```sh
python3 -m replay collect /path/to/session.jsonl --include-body --paths mask --names mask --output /path/to/history-with-body.json
```

`--paths home`（既定）はホームの利用者名とClaudeのプロジェクト符号化パスを除去し、残りのファイル名・相対パスを保持する。`--paths mask` はパスの表示をさらに隠す。`--names mask` はツール名・イベントカテゴリ等の表示名を隠す。Read/Write/Edit の操作分類は状態計算に必要な固定列挙値として残る。識別子をすべて匿名化する機能ではない。本文中の任意の顧客名や独自形式の秘密値を網羅的に検出する保証はないため、既定の本文未収集を維持し、書き出しは共有前に確認する。

再取り込み・遅延到着は既存履歴を指定し、新しいファイルに改訂を書き出す。既存出力・入力への上書きは拒否する。秘匿ポリシーを途中で変更することも拒否する。

```sh
python3 -m replay collect /path/to/session.jsonl --base /path/to/history.json --output /path/to/history-revision2.json
```

同じ入力だけを再取り込みしてもイベントを二重計上しない。新しい行、出所、欠落情報は改訂に反映される。時点位置は改訂ごとに変わるので、`revision` とイベントIDを併せて使う。

## 段階1の決定と実測根拠

保存済みログのフィールド名と型を参照し、変換仕様を定めた。

既存 `hooks/wk-session-state.py` の `transition()` / `update_state()`、`config/wk-state-hooks.json`、`tests/test_wk_state_hook.py` も読んだ。フック入力は **このrepoで扱う契約** を根拠に対応する。保存済みフック入力の実機アーカイブは確認していない。既存フックは最新 `state.json` を上書きし、subagent入力は親の状態に適用しない。履歴アーカイブではないので、スナップショットから過去の待機や終了を捏造しない。この実装は `hook_event_name` を持つ保存済みJSONL入力だけを扱い、既存 `state.json` をフック入力として解釈しない。

| 確認した元フィールド | 共通履歴への対応 | 欠落・制約 |
| --- | --- | --- |
| `uuid`, `sessionId`, `parentUuid` | 出所の記録ID、セッションID、会話上の親参照 | `parentUuid` は会話の接続。依存・起動親とは扱わない |
| `timestamp`（文字列）、元行順序 | UTCの発生時刻、行順序 | タイムゾーンなし・不正時刻は未取得。端末時計は未検証 |
| `message.role`, `message.content`（文字列/配列） | `message`、本文収集範囲 | userという製品ロールだけから人間の介入とは断定しない |
| `content[].type=tool_use`, `id`, `name`, `input` | `tool.started`、処理ID、ツール表示名 | セッション・主体・処理IDが一致するものだけ対応付ける |
| `content[].type=tool_result`, `tool_use_id`, `is_error`, `content` | `tool.finished`、観測された成功/失敗 | 開始欠落は残す。結果の欠落は実行中/完了の証拠にしない |
| Read: `file_path` | ファイルのアクセス記録 | 読み出したファイルの完全な版は保証できない |
| Write: `file_path`, `content` | 成功結果と結ぶファイル版、許可時の秘匿済み内容 | 元ディスクの内容を読み直さない。成功報告に基づく版 |
| Edit: `file_path`, `old_string`, `new_string`, `replace_all` | 成功結果と結ぶ版・許可時の入力差分 | 部分差分を完全なファイルに補完しない |
| Bash: `command`, `description`, `timeout`, `run_in_background` | 許可時のみ秘匿済み引数 | コマンド実行・検証合格の自動判定はしない |
| Agent: `prompt`, `description`, `subagent_type`, `run_in_background` | 通常のツール処理、許可時のみ引数 | 確認できない子主体や依存先を作らない |
| `agentId` / `agent_id`、subagents配下の `agent-…` ファイル名 | 観測された主体識別子 | main と別レーン。sidechainのID不明時は出所ごとの孤立主体 |
| `message.id`, `message.usage` | メッセージごとの利用量スナップショット | 同じメッセージの断片を加算しない。費用には換算しない |
| `toolUseResult`（文字列/辞書、`stdout/stderr/interrupted`、`filePath/structuredPatch/originalFile` 等） | 初期版では直接取り込まない | 形状は確認済み。対応が明確なcontentの結果を使用する |
| フックの `hook_event_name`, `session_id`, `tool_use_id`, `tool_name`, `tool_input` | 処理イベント、セッションのphase | 元にtimestampがなければ発生時刻は未取得 |
| フック `PermissionRequest` / `Elicitation` / AskUserQuestion / ExitPlanMode | 明示された待機状態 | 待機の開始根拠を持つ。無記録区間を待機とは呼ばない |
| フック `Stop` の `background_tasks`, `session_crons` | background / idle / unknown | 両配列がない場合はunknown。Stopは仕事の完了ではない |
| フック `StopFailure`, `SessionEnd` | failed / ended | セッション状態と成果の採用・仕事の成功を分離する |

実ログの `file-history-snapshot`、system、queue-operation等や未知のレコードは `record.unsupported` として出所・件数を残す。thinking・画像等は `content.omitted` に変換し、本文を保持しない。製品固有のオブジェクトはアダプタの内側に留める。仕事の要求、受け入れ条件、実行ID、承認の帰結、成果採否、リトライの対応、依存関係、モデル内部の思考は未取得。時刻・文字列の類似から補完しない。

## 共通履歴・改訂・根拠

保存形式は単一JSON。分散基盤・時系列DB・外部サービスは不要。`schema_version=1`、`adapter_version=saved-logs-3`（段階3の `saved-logs-2` と段階2の `claude-code-1` も読み込み可能）、`reducer_version=2`（旧履歴の版1も読み込み可能）、秘匿処理の版と取得範囲を固定する。

各イベントは以下を保持する。

- イベントID、種類、セッションID、主体ID、処理ID。仕事/実行の対応がないものはnull。
- 元ログの発生時刻、収集器への取り込み時刻 `received_at`、元ファイル内の行順序・ブロック位置。保存取り込みの配信時刻・受信遅延は未取得。ライブではその行を取り込んだpollの時刻であり、実行元からの配信時刻とは区別する。
- 元記録ID、確認できた会話の親参照。再試行・依存先は未取得ならnull。
- 秘匿済みの選択項目、観測由来という区分、秘匿状態、時計未検証・時刻欠落。
- 根拠の出所ID、秘匿済みファイル表示名、1始まりの行番号、0始まりの **バイト** オフセット、長さ、元行のSHA-256。

出所IDは元ファイルの絶対パスのハッシュ。根拠の元行本文は保存しない。同じセッション・主体・元uuid・ブロック位置・種類を同じイベントとする。元uuidがなければ出所と行位置で識別し、別ファイルの同文を推測で統合しない。uuidの違う正当な再試行は残す。同じ識別子に異なる選択項目がある場合は衝突として表示し、別イベントを保持する。コピーされた同一イベントは根拠を複数保持する。フックとtranscriptはイベントとして自動統合せず、明示的なsession/tool IDが一致する場合だけ同じ処理区間へ関連付ける。

出所内の行順序を維持し、各出所の先頭イベントから発生時刻順にマージする。欠落時刻と同時刻は出所IDで安定させる。時計の逆行でも元の行順序を反転させない。この並びは因果関係の証明ではない。クロック同期がないため、異なる出所間の厳密な前後関係や所要時間・律速経路は算出しない。HTMLの空白区間は「記録時刻の差」と明示する。

改訂ハッシュにはイベント・根拠・出所品質・秘匿ポリシー・処理版を含める。新しいイベントがなくても変換失敗等の品質が変われば改訂が変わる。オフラインで読み込んだ時刻 `received_at` は取り込みメタデータであり、この意味上の改訂ハッシュから除外する。途中状態キャッシュを作らないので、古いキャッシュを使う問題はない。

`evidence` は利用者が明示した元ファイルを読み直し、出所ID・オフセット・行ダイジェストを照合する。返すのは当初の収集範囲に沿う **秘匿済み選択項目のみ**。違うファイルは `source_mismatch`、削除・不在は `deleted_or_unavailable`、元行の変更は `source_changed` と示す。生ログを開く `file://` リンクは生成しない。

## 状態再構成と表示

`replay/state.py` は収集・描画から独立した決定的なreducer。`reconstruct(history, N)` と、先頭から同じイベントを `apply()` した結果を一致させる。適用は記録の読み取りとメモリ内計算だけで、モデル呼び出し・ツール起動はない。

- セッションの観測されたphaseと、仕事の完了・採用を分ける。最終メッセージが「done」でも仕事の完了を確定しない。
- ツールは入力・結果・開始/終了の取得有無・根拠を保持する。終了欠落は `end_not_observed`。結果だけあれば開始をnullのまま保持する。
- ファイルはアクセスと成功報告の版を保持する。Writeの許可済み全文はその版に保存できる。Editの差分だけで完全な内容を生成しない。検証・採否は `not_observed`。同じパスの別操作は別版とする。
- メッセージは製品ロールと収集範囲・根拠を保持する。利用量はmessage IDごとの最新スナップショットで、親子の小計を加算する集計は設けない。費用はnullで、0円とは表示しない。
- セッションID不明の別出所は同じ主体・処理へ統合しない。すべてマスクされたファイルパスも、同一ファイルだとは断定せず処理ごとに分離する。

`show --at` の状態部分には指定位置までのイベントしか適用しない。観測品質のsourcesは選択した履歴改訂全体の取り込み品質を示す。これは「当時までに受信した情報」の再現ではない。ライブの各改訂はそのpollまでの観測情報だけを含み、`received_revision` として区別する。保存取り込みは `retrospective_revision`。ライブ終了改訂のリプレイには同じreducerと取得範囲を適用する。

表示は静止状態で結果と観測品質を読める。HTMLのログ文字列はHTMLエスケープし、CSPでスクリプト・外部読み込み・フォーム送信を拒否する。文字列内のコマンド・リンク・埋め込みHTMLを実行しない。終了欠落、本文未収集、未対応、変換失敗、上限停止を表示し、原記録が完全とは主張しない。

## 秘匿・保存・容量

秘匿処理は共通イベント生成の **前** に適用する。本文未収集モードでも、表示名、識別子、パスに秘匿処理を適用する。明示収集時は辞書・配列の値と辞書キーも処理する。Authorization、Cookie、password、secret、token、API key、既知のトークン接頭辞、JWT、PEM秘密鍵、メール、URL資格情報、ホームパスを除去する。生入力を例外メッセージに含めず、CLIの失敗表示は固定文言にする。

原記録は利用者の管理下にある元ログだけ。複製しない。変換失敗は本文を隔離保存せず、根拠位置・失敗理由・件数を記録する。合成フィクスチャは `tests/test_replay.py` 内で作り、一時ディレクトリに置く。実ログ検証の出力はメモリ上だけで、repoには保存しない。

上限は1行4 MiB、1出所64 MiB、履歴100,000イベント。超過時は品質をtruncatedとして示し、それ以降を完全な記録として扱わない。履歴の読み込みも64 MiBを上限にする。大規模な長期保存・検索・バックプレッシャーは対象外。ファイル以外の入力（FIFO等）を拒否する。出力は新規作成のみ、権限0600。出力先の親ディレクトリは事前に用意する。

保持する派生物は利用者が選んだ履歴JSON・比較sidecar・HTML/テキスト・追従改訂・映像パッケージで、索引・キャッシュ・要約・秘密値の別保管はない。出力には履歴改訂と元記録の根拠を含める。削除・保存期限の対応は、管理する改訂JSONと当該改訂の書き出しを一緒に削除する運用とする。自動期限削除や管理外コピーの削除は実装しない。元記録削除後の根拠の再照合は上記の不在表示になる。

## 作成ファイル

| ファイル | 責務 |
| --- | --- |
| `replay/__init__.py` | 共通形式・アダプタ・再構成の版 |
| `replay/privacy.py` | 保存前の秘匿・取得範囲 |
| `replay/claude.py` | 実測形式からの選択・変換 |
| `replay/history.py` | 読み取り専用収集、改訂、重複制御、根拠照合 |
| `replay/state.py` | 決定的な状態再構成 |
| `replay/view.py` | CLI時間軸と安全な静的HTML |
| `replay/__main__.py` | collect/show/evidence CLI |
| `tests/test_replay.py` | 合成フィクスチャと110テスト（段階2/3の74件・段階4追加36件） |
| `docs/replay.md` | 対応表、運用、制約、検証記録 |

## 検証と採用条件

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
```

合成テストで、秘密値除去、本文未収集、元行とのバイト位置照合、再取り込み・遅延到着・ID衝突、任意位置/順次適用の一致、開始/終了欠落、待機・Stop・終了の区別、部分差分、利用量の重複防止、改訂品質、HTMLの非実行性、入力の非変更、境界・版・ポリシーの拒否を検証する。

実ログ1件の縦通しでは123行から135イベント、変換失敗0、未対応103、ツール7件・ファイル2件を確認した。本文未収集で取り込み・末尾状態・静的HTML生成をメモリ内で実施し、根拠1件を再照合し、元ファイルのSHA-256が前後で一致した。実ログ由来の本文・フィクスチャ・HTMLは保存していない。未対応件数は完全な取得範囲ではないことを示す。

最終版のPython全体テストは150件、144件成功・6件スキップ（失敗・エラー0）。追加37件はすべて成功。既存6件はrepo外の `~/.claude/hooks/rm_f_session_scope_guard.py` が不在のため、既存テストの `skipUnless` 条件によるスキップ。最終版を別の保存済み実ログ87行・99イベントでも通し、変換失敗0・未対応69、ツール6件・ファイル1件、根拠照合・元ログ不変・HTML生成を確認した。いずれも出力は永続保存していない。

段階2の機能検証と、段階2を採用するかの実務評価を分ける。第10〜11章の「元ログとの照合」は自動テストと実ログの照合で確認する。「調査時間の比較」は **人間による未測定の採用条件**。改善効果・誤判断の減少・完全な履歴取得はまだ実績として主張しない。

調査時間を測る前に、以下の問いと正解を固定する。合成テストが機械的な正解の根拠になる。元ログだけを読む条件とCLIを使う条件で、同程度の別履歴を入れ替え、所要時間と誤判断を記録する。

| 問い | 答え合わせの根拠 |
| --- | --- |
| 開始だけのツールは成功か | `test_missing_end_is_not_success_or_confirmed_running`：終了未観測 |
| 成功したWriteは検証済みか | `test_success_file_version_has_no_verification_or_acceptance`：検証・採否未観測 |
| 承認待ち・Stop・終了は同じか | `test_hooks_wait_stop_end_and_failure_are_distinct`：別phase |
| 同じ操作は再試行か再取り込みか | `test_duplicate_ingestion_and_copy_deduplicate_but_retry_does_not`：元uuidの差 |
| 結果表示から元記録へ戻れるか | `test_evidence_offsets_are_bytes_and_can_be_verified`：元行ダイジェスト |

段階3の追加仕様は以下に示す。段階4で追加するライブ表示・映像を除き、再実行、自動統率、AI原因分析、料金表からの自動費用推計は対象外。仕事・実行・受け入れ条件は元ログに存在するかのように補完せず、利用者が根拠付きで宣言したものと取得済みの観測を分ける。


## 段階3: Codex 収集形式の決定根拠

Codex の保存済み rollout 形式を入力として扱う。他版・他実行経路の完全対応は主張しない。

| 実物で確認したフィールド | 共通履歴への対応 | 境界・不明点 |
| --- | --- | --- |
| 外側の `type`, `timestamp`, `ordinal`, `payload` | イベント種類、UTC時刻、出所順序、元記録識別 | ordinalはセッション内の記録IDとして使用。ない場合は出所/行番号。時刻は時計未検証 |
| `session_meta.payload.id`、利用量等の `session_id` / `thread_id` | セッションID | 明示IDに `codex:` 名前空間を付ける。メタデータ内と明示IDが矛盾した行は変換失敗。欠落時は孤立 |
| `session_meta.git.commit_hash`、`base_instructions.text` | `conditions.observed`、開始時コミット、指示のダイジェスト | 開始時差分とスキル版は不明。指示本文は保存しない。コードを再取得しない |
| `turn_context.model`, `effort` | `conditions.observed`、モデル設定 | 途中の設定変更をvariantsとして保持。最新設定だけを開始条件に見せない |
| `response_item` のmessage、contentのinput_text/output_text | `message` | 本文は既定未収集。reasoning/暗号化内容/画像は収集範囲外 |
| custom/function tool callの `call_id`, `name`, `input` / `arguments` | `tool.started` | 構造確認でcustom_tool_callを実測。function_callは同じ選択項目の対応を合成テストで確認。入力は明示許可時だけ秘匿して保持 |
| custom/function tool outputの `call_id`, `output` | `tool.finished` | 出力本文から成功・失敗を推測しない。機械的な終了状態がなければunknown |
| `event_msg.item_completed.item` のCommandExecution、`id`, `status`, `exit_code` | `tool.finished` | call_idとの対応は未確認。コマンド・時刻の類似で結ばず、開始欠落の別記録として残す。UserMessage/AgentMessage等の複写はunsupportedとし本文を二重収集しない |
| token_countの `info.total_token_usage`、token_usage_recordの `thread_token_usage` | `usage.observed`、共通のsession_snapshot | 同一セッション/主体の累積スナップショットを置換する。last_token_usage、turn_token_usage、usageを重ねて加算しない |
| 利用量のinput/output/cached/cache_write/reasoning/total各tokens | フィールドごとの数量 | 正の整数と0のみ。内訳とtotalを足した新しい総量は作らない。料金・rate_limits・契約枠は費用に換算しない |
| task_started / task_complete | active / idle | turnの終了は仕事の受け入れ成功を意味しない |
| world_state等の未知形式 | `record.unsupported` | 元位置と件数を保持し、任意のpayloadを共通履歴へ持ち込まない |

`replay/codex.py` 内でpayload/item等の製品固有構造を解釈し、共通履歴はClaudeと同じmessage/tool/usage/conditions/sessionイベントに変換する。コレクタ名は出所の変換処理情報としてだけ保持する。共通の状態計算と比較は製品別分岐を持たない。`collect --product auto` は最初の有効なJSONオブジェクトの既知エンベロープで選択する。断片ファイルは `--product codex` / `claude` で明示できる。メタデータより前のID不明イベントを後から推測で接続しない。

```sh
python3 -m replay collect /path/to/rollout.jsonl --product codex --output /path/to/codex-history.json
```

## 段階3: 仕事・実行・条件の別ファイル

`replay/comparison.py` は収集済み共通履歴を変更せず、複数履歴を埋め込んだ比較用sidecar JSONを新規作成する。仕事は目的と受け入れ条件、実行は1回の試行として扱う。仕事に複数実行、実行に複数セッション/履歴を結べる。改訂とセッションID/主体ID/イベントIDを利用者が明示し、仕事や実行IDを時刻・名称・成功メッセージから作らない。セッションIDがない記録はイベントIDで明示選択するまで孤立のまま残す。選択されなかった記録を `orphans` に保持する。同一イベントを複数実行へ割り当てる指定、解決できないID、秘匿ポリシーの混在は拒否する。

manifestの最小例（revisionとIDは収集済み履歴の実値を指定する）:

```json
{
  "works": [{"id": "job-1", "requirement": "修正要求", "acceptance": "受け入れ条件"}],
  "runs": [{
    "id": "attempt-1", "work_id": "job-1",
    "selectors": [{"revision": "HISTORY_REVISION", "session_id": "EXPLICIT_SESSION_ID"}],
    "conditions": {
      "starting_code": {"commit": "START_COMMIT", "diff": "unknown"},
      "model_settings": {"model": "MODEL", "effort": "EFFORT"},
      "instructions_skills": "unknown"
    },
    "outcome": "unknown"
  }]
}
```

selectorsには `actor_id`、または `event_ids` 配列も指定できる。各条件は `value / basis / evidence` を持つ。7条件はrequirement、starting_code、model_settings、instructions_skills、tools、acceptance、observation_scope。未取得はvalue=unknown、basis=not_observed。原ログの条件イベントとツール名/観測品質はobservedとして保持し、manifestの明示指定はdeclaredとして保存する。宣言で既存の観測を上書きせず `observed` を併記する。manifestそのもののSHA-256とバイト範囲を根拠に付け、元ログにない要求・評価を原ログの事実として表示しない。履歴・manifest・注釈のすべてに保存前の同じ秘匿ポリシーを適用する。

```sh
python3 -m replay bundle /path/to/claude-history.json /path/to/codex-history.json --manifest /path/to/manifest.json --output /path/to/comparison.json
python3 -m replay compare /path/to/comparison.json
python3 -m replay compare /path/to/comparison.json --run attempt-1
python3 -m replay compare /path/to/comparison.json --run attempt-1 --at 10 --format html --output /path/to/comparison.html
```

compareの一覧は全実行と横断集計、詳細は選択実行の状態と集計、`--at` はその実行の選択イベントを出所順序でマージした位置。元の履歴位置とは別なので、根拠はイベントIDと元行/オフセットで結ぶ。一覧・詳細・末尾再生は同じ `aggregate()` / `_aggregate()` を使う。観測範囲が同じ場合は数量を同一にし、部分再生では適用済みイベントだけを数量に含める。元ログの行は再実行しない。

費用はmanifestの各runに `costs` 配列で宣言できる。各項目は `id, amount, currency, basis, covers, event_ids` を必須とし、推計方法の版は `method_version`。basisはactual_billed / estimated / observed_subtotal。event_idsは当該実行の根拠イベント、coversは**その費用が含む明示的な計量単位ID**の配列。coversは比較ファイル全体で共通のID空間とする（異なる請求・独立実行の単位には異なるIDを指定）。親のcoversが子の単位を含む場合は親だけを加算し、除外した子とその根拠も表示する。部分重複や同じ範囲の金額矛盾は合計unknownにして、勝手に按分しない。異なる通貨・basisを合算しない。取得・宣言した範囲だけの値であり、請求総額や定額契約の追加料金とは扱わない。費用なしは空の区分として表示し、0円を生成しない。料金表の取得・自動推計は行わない。

利用量は同じ計量IDの最新スナップショットを使い、同一主体のセッション総量がある場合はその範囲のメッセージ利用量を重ねない。親が子を包含するという製品仕様を実ログから確認できていないため、親子の利用量包含関係は補完しない。取得項目ごとのスナップショット小計であり、実行ごとの完全な増分利用量・費用は断定しない。

開始/終了がそろい同じ出所時計の処理だけで、合計処理時間と区間和集合の時間を分ける。並列10分×2処理なら合計処理時間20分、観測区間和集合10分。同一時計でない区間の並列経過時間と複数出所の全体経過時間はunknown。時計逆行、開始/終了欠落、異なる時計で結ばれた処理はincomplete_intervalsに残す。時間はすべてrecorded_clock_unverifiedと明示する。人間の介入時間、再作業、律速経路、完全な仕事の経過時間は根拠不足なら不明。

## 段階3: 条件差と注釈・根拠

条件の値・未知項目・差を実行ごとに表示する。通常はmode=correlation。条件が同じに見えるだけで条件統制比較へ昇格させない。manifestで `experiment` のprotocol、controlled_fields、varied_fieldsを明示し、7条件を漏れなく重複なく分類し、すべての条件が既知、統制対象が同じ、宣言が既知の観測に矛盾しない場合のみmode=recorded_conditions_controlledと表示する。条件を変えた複数回の実行を束ねられるが、統計的な効果推定や有意差検定は行わない。いずれのmodeでもranking=not_inferred。記録外の変数まで統制したとは扱わず、異なる条件の成功/失敗から優劣・因果を生成しない。

注釈は別改訂へ追記する。対象実行/イベントID、仮説、反証候補、確認状態、解釈という区分、使用モデル/方法版（未指定はunknown）、履歴改訂と根拠位置を保持する。確認状態は利用者の宣言であり、自動分析や成功認定ではない。同じ注釈はIDで二重追加しない。既存の履歴・比較・注釈ファイルは上書きしない。

```sh
python3 -m replay annotate /path/to/comparison.json --run attempt-1 --events EVENT_ID --text '観測した事実' --hypothesis '改善仮説' --counterevidence '反証候補' --status unverified --method-version manual-v1 --output /path/to/comparison-annotated.json
python3 -m replay evidence /path/to/comparison-annotated.json --run attempt-1 --event EVENT_ID --source /path/to/original.jsonl
python3 -m replay manifest-evidence /path/to/comparison.json --source /path/to/manifest.json
```

全イベント、既知の集計値、注釈は元ログのsource_id/行/バイト範囲/digestを辿れる。条件宣言と費用宣言にはmanifestの根拠も付く。manifest-evidenceは一致/変更/削除/違う出所を返し、生のmanifest内容は出力しない。HTMLでは集計・条件・注釈から共通イベントの根拠へリンクする。未取得の値には存在しない根拠を捏造しない。比較ファイルはcomparison_version=1と内容ハッシュを持ち、注釈追加等で新改訂になる。元の履歴改訂は固定する。

新設ファイルは `replay/codex.py` と `replay/comparison.py`。既存history/state/view/CLI/版情報、tests/test_replay.py、本書を拡張した。bin/hooksは無変更。比較ファイル/manifestも読み込み64 MiB上限・出力0600・新規作成のみ。派生物の削除運用には比較ファイルと注釈改訂も含める。元ログを複製したファイル、実ログフィクスチャ、外部送信は追加しない。ライブ表示・映像出力・区間操作は後述の段階4で追加する。

段階3実ログ検証: Claude 13行→18イベント、変換失敗0・未対応6。Codex 105行→110イベント、変換失敗0・未対応15。各ファイルの先頭/末尾根拠2件を再照合し、状態・静的HTMLをメモリ上だけで生成、検証前後のSHA-256一致を確認した。本文・実ログ由来HTML・共通履歴はrepoに保存していない。これはクラッシュしないことと根拠整合性の確認であり、完全取得・実務改善・条件統制実験の実施実績ではない。

段階3最終検証: `python3 -m unittest discover -s tests -p 'test_*.py'` を最終コードから実行し、187件中181件成功・既存6件スキップ、失敗/エラー0。replayの74件（段階2既存37件+段階3追加37件）はすべて成功。スキップは従来と同じrepo外のrmスコープguard不在によるもの。条件差/統制宣言、元履歴不変、全位置の状態一致、一覧/詳細/末尾再生の数量一致、複数実行の包含費用と並列時間、未知/矛盾する範囲、注釈とmanifestの根拠照合、2製品混在、秘匿化、保存CLIを合成フィクスチャだけで検証した。


## 段階4: ライブ表示と観測時点

設計書第1〜12章を通読し、第2・3・5・6・7・9〜11章の境界を実装基準にした。既存の収集とライブ追従は `history.ingest()` を共有し、収集対象の選択・秘匿化・全ブロックの検証・重複制御を共通履歴への挿入前に行う。元ログは `O_RDONLY` で開き、通常ファイル以外を拒否する。元エージェントへの書き込み、フック、起動・承認・再試行、外部通信は追加しない。

```sh
python3 -m replay follow /path/to/session.jsonl
python3 -m replay follow /path/to/rollout.jsonl --product codex --interval 1 --polls 10 --output /path/to/new-live-revisions
```

出力未指定時は変更した改訂の状態・時間軸・根拠をターミナルへ表示する。`--output` は**存在しないディレクトリ**を指定する。改訂ごとの `revision-00001.json` / `.html` を新規保存し、標準出力には改訂番号と件数だけを表示する。ブラウザの自動更新は行わず、各HTMLはその受信改訂の固定表示になる。`--polls` 未指定時はCtrl-Cまで追従する。Ctrl-Cは観測だけを止め、実行元には信号を送らない。`--interval` はpoll終了後の待ち時間（0.01秒以上）であり、処理時間を含む更新周期ではない。

取得範囲の既定と `--include-body` / `--paths` / `--names` はcollectと同じ。フォロワー開始後のポリシー変更・保存済み途中カーソルからの再開は提供しない。新しくfollowすると先頭から読み、永続するのは秘匿済み改訂だけである。ライブ改訂を `collect --base` で再収集すると世代・観測品質を失うため拒否する。ライブ改訂はshow/replay/movie/bundleで閲覧・共有できる。

追従カーソルはメモリ内のバイトoffset・元行番号・出所内の累積順序・Codexセッション文脈・不完全行を持つ。改行が来るまで、有効なJSONに見えても取り込まない。UTF-8途中分割もバイト列のまま保留する。1poll・1出所の追加読み込みは1 MiBまで。不完全行は4 MiB、1世代の読み込みは64 MiB、全改訂のイベント集合は100,000件で停止する。上限、変換失敗、未対応、`pending_bytes`、`unread_bytes`、不在状態を出所品質に残す。生の不完全行・失敗本文は共通履歴へ保存しない。

inode/device変更を回転、サイズ減少を切り詰め、既読末尾最大4 KiBの変化を再書き込み/切り詰め後の再伸長として検知する。旧イベント・根拠・欠落候補を保持し、世代を増やして新しいファイルを先頭から読む。不完全行を破棄した長さと変更検知の根拠範囲・ダイジェストも記録する。旧根拠の再照合で現ファイルの内容が一致しなければ `source_changed` となる。回転先ファイルを自動探索しない。

元IDなしの行は世代を含む識別子で別イベントにする。セッションID不明の場合は世代を跨いで処理や利用量を結び付けない。明示セッションIDと元記録IDが同じ再送は従来どおり重複制御する。出所内順序は世代を跨いで維持し、別出所の遅延到着では共通位置を再計算する。描画・状態キャッシュを持たないため、古い位置の状態を流用しない。世代を跨ぐ時計の経過時間は比較集計でも未取得とする。

同一inode・同サイズで末尾を保持する任意の過去行編集や、複数pollの間に一度も観測できなかったローテーションは完全検知できない。毎poll全ファイルを読み直さず、追記ログとしての調査性能を保つための制約である。完全取得を主張せず、明示した根拠の再照合では元行全体のダイジェストを確認する。

`received_at` はpollの取り込み時刻。発生時刻とは別で、記録されていない配信遅延・原因を推測しない。各受信改訂を保持すれば「当時までに観測した情報」を確認できる。後の改訂で選択した過去位置は、後から得られた観測品質を含むので、当時の改訂そのものとは区別する。同じ改訂を用いるライブ末尾・show・区間末尾の状態は一致する。

## 段階4: 区間再生と状態の整合

```sh
python3 -m replay replay /path/to/history.json --start 20 --end 40 --at 25
python3 -m replay replay /path/to/history.json --start 20 --end 40 --speed 2 --format html --output /path/to/new-range.html
```

開始/終了は共通履歴のイベント位置で、両端を含む。`--at` は開始の1つ前から終了まで指定できる（テキストのみ）。開始位置0、逆順、空履歴、範囲外は拒否する。改訂により位置が変わるので、改訂・イベントID・元行/バイトoffsetを併せて保持する。

再生は開始の1つ前の全prefix状態を一度再構成し、開始から終了まで順次適用する。途中から開始したツール結果でも、区間前の開始・入出力・版・利用量の文脈を失わない。終了後のイベントを適用しない。全位置で直接seekと同じ状態を合成テストで照合した。保持用の `segment.frames()` は独立スナップショットを返す。内部の描画用ストリームは借用状態を直ちにシリアライズし、毎フレームの全状態複製を避ける。永続キャッシュは作らない。

HTMLは初期停止、再生/停止、前/次のイベント、位置選択、0.5/1/2/4倍の速度を備える。全prefix状態と選択区間・イベントID・取得範囲・元行根拠を確認できる。ログ文字列はHTML/XMLエスケープし、実行するJavaScriptは固定したプレイヤーコードだけで、CSPのSHA-256で許可する。ログ本文をスクリプトへ埋め込まず、外部読込・通信・フォーム送信を拒否する。既存show/compare HTMLのスクリプト禁止は維持する。

## 段階4: 共有用映像の形式と根拠

```sh
python3 -m replay movie /path/to/history.json --start 20 --end 40 --speed 2 --output /path/to/new-storyboard
```

**SVG連番 + ローカルHTMLプレイヤー**を映像の一次形式に採用した。標準ライブラリだけで生成でき、停止中の文字・状態・根拠リンクを保てる。バイナリ動画のエンコード依存を観測経路に入れず、説明用の編集・圧縮出力という設計書の定義を満たす。MP4/GIFの直接生成は行わない。必要なら利用者が選んだ外部SVGラスタライザでPNG化し、manifestのフレーム時間を用いてffmpeg等で変換する。この任意工程は本ツールから起動せず、ラスタ化動画にはパッケージのmanifest・根拠HTMLも添付して参照を保つ。

新規ディレクトリ0700、内部ファイル0600。既存パス・入力・シンボリックリンクへの上書きは拒否する。

| 出力 | 内容 |
| --- | --- |
| `index.html` | 停止・前後移動・位置・速度を持つ閲覧プレイヤー |
| `frame-00000.svg` 等 | 開始前のbaselineと各イベント適用後の観測状態。固定レーンでセッションphaseとツール状態を文字表示 |
| `manifest.json` | 親履歴改訂、処理版、対象区間、時間変換、非表示項目、注釈の出所、全フレーム位置と根拠 |
| `history.json` | 終了位置までの共通履歴prefix。親履歴改訂を保持した明示的な投影 |
| `evidence.html` | 終了位置までの時間軸・全イベントと元行根拠・開始前状態 |

共有範囲は「選択区間 + 状態再構成に必要な開始前の**全prefix文脈**」。区間前の秘匿済み本文・選択項目も含まれるため、区間だけの情報公開を意味しない。終了後のイベントは書き出さない。全prefix文脈と収集ポリシーをmanifestに明示する。共有前にパッケージ全体を確認する。派生物を削除する運用は追従改訂・区間HTML・映像パッケージ全体にも適用する。

各SVGは親履歴改訂、位置、同じreducerの状態、根拠情報、時間変換をmetadataに保持し、`evidence.html` の該当時点・元行/offsetへリンクする。manifestはフレームの現在イベント根拠と、全状態根拠を辿る `history.json` / `prefix_end` を保持する。開始前0には架空イベントを作らず、専用の開始前状態パネルへ戻す。現在イベント以外のツール・版・利用量の根拠も状態内に保持する。

同じ出所**世代**の全時刻が取得済みで非逆行なら、その記録時刻差を `--speed` で全レーン共通に変換する。待機を推測せず、長い空白も省略しない。元経過時間・各記録時刻・圧縮率・空の省略区間一覧をmanifestに残す。baseline/末尾は説明上0.5秒の保持と明示する。時刻欠落・時計逆行・複数出所/世代なら `event_steps_not_elapsed_time`、各0.5秒のイベント順表示にし、元経過時間と圧縮率はnull。並列関係や厳密な経過時間をこの表示から推定しない。

実記録は `basis=recorded_history`。補足説明・仮想例・注釈は追加せず、空配列/出所noneを保持する。SVGで非表示にする本文・ファイル・利用量、長いラベルの省略、3件目以降のツール根拠を明示し、完全な秘匿済み値はmetadata・根拠HTMLに残す。成功経路、因果の矢印、未取得の状態を演出で補わない。

フレームはbaselineを含め最大1,000件。区間HTMLは64 MiB、映像パッケージは合計64 MiB、追従保存のJSON/HTMLは各64 MiBで拒否する。大規模履歴は小さい区間を選ぶ。出力失敗時は新規ディレクトリに途中ファイルが残り得るため、CLI成功とmanifest/indexの両方を確認してから共有する。既存ファイルへの上書きや元実行への操作に切り替える回復処理はない。

## 段階4: 性能実測と受け入れ範囲

測定環境: macOS arm64 / Python 3.14.5。合成JSONL 2,000イベント、366,890バイト、すべてmessage、同一セッション。実ログ本文は測定フィクスチャに使わない。端末負荷で値は変動する。seek/ストリームは5回、各位置seekは3回、無変更pollは20回の中央値。初回/追記pollは1回の実測。

| 操作 | 所要時間 |
| --- | ---: |
| 従来の直接末尾seek（2,000イベント） | 117.050 ms |
| 区間1901〜2000のbaseline + 100イベントを描画用ストリームで再生 | 199.834 ms |
| 同じ101位置を毎回先頭から直接seek | 10,659.888 ms |
| live初回2,000行取り込み・改訂・独立スナップショット返却 | 1,312.824 ms |
| live無変更poll（CLIの変更時のみ返却） | 0.175 ms |
| live無変更poll（APIで独立スナップショットを要求） | 83.991 ms |
| live100行・18,400バイト追記後の取り込み・改訂・スナップショット返却 | 1,460.004 ms |

I/Oは追加分と検知用最大4 KiBだけを読み、無変更pollは全履歴のコピー/ソート/改訂を避ける。変更時の共通順序・改訂ハッシュ・独立スナップショット生成は履歴サイズに応じた負担がある。SVG/HTMLの出力サイズはprefix状態×フレーム数にも依存する。計測はネットワーク・モデル・エージェント起動を含まない。ライブ中の全履歴描画や大規模共有の上限は上記の通りで、リアルタイムの遅延保証はしない。

既存show/collect/compareの公開入口を維持し、既存187件と段階4の追加テストで品質退行を検証する。機械的な区間再生の負担比較と、人間が根拠へ到達する調査時間は別である。第11章の実務調査時間・誤判断率は今回も未測定で、改善効果や段階4の実務採用を検証済みとは主張しない。



ブラウザ確認は合成フック履歴だけを一時領域へ生成し、独立したheadless Chromeプロファイルで実施した。初回に再生/停止・前/次・位置選択、表示フレーム1件、SVG表示を確認し、スクリーンショットを目視した。最終版でのブラウザ再確認は独立プロファイルでもChrome起動タイムアウトになり、完了していない。最終プレイヤーのJavaScript構文検査、HTML/XMLのエスケープ・CSP・状態/根拠照合は通過した。製品と自動テストにChrome依存は追加しない。

段階4の変更はhistory/state/view/comparison/CLI/版情報と本書・合成テスト。新設 `replay/live.py` はカーソルと追従品質、`replay/segment.py` はprefix区間再構成、`replay/movie.py` は根拠付きSVG/HTMLの出力を担当する。bin/hooksは変更しない。段階5以降・再実行・制御・モデル内部思考の再現・自動原因断定・費用取得・完全環境復元は追加しない。

最終コードから `python3 -m unittest discover -s tests -p 'test_*.py'` を実行し、223件中217件成功・既存6件スキップ、失敗/エラー0（90.121秒）。replayの110件はすべて成功で、段階3までの74件を含む。追加36件は追記、改行/UTF-8保留、回転/切り詰め/再伸長、原根拠照合、世代ごとの孤立・時計・利用量、範囲と全位置整合、秘匿化、非実行性、CLI出力境界、旧版互換を合成データだけで検証した。最終JavaScript構文、CSPハッシュと固定スクリプトの一致、Python構文・末尾空白も検査した。

追加で `tests/test_*.sh` 全11本も実行したが、既存7本が失敗した。6本は廃止済み `wk_scratch_dir` 呼び出しで起動できず、`test_wk_common.sh` はSID登録名の候補除外ケースのscreen起動待ちタイムアウトで失敗した。残る4本は成功。replayを呼ばない既存シェルの問題で、bin/hooksと該当テストは変更していない。このため「tests/の全形式を全green」は未達であり、Pythonの223件成功/既存スキップとは区別する。
