# wk セッション状態監視

## 結論

監視には送信APIの `sc cmd` を使わず、read-only の `sc status` を使う。
推奨構成は、Claude Code lifecycle hooks、current screen viewport、screen配下の
プロセス木を突き合わせるハイブリッド方式である。どの観測でも `idle` を証明できない
場合は `unknown` とし、空き扱いしない。

```sh
sc status --json --match 'project-b-*'
sc status project-b-11
```

`sc cmd <name> ""` は状態probeではない。空のpasteとEnterを送信し、送達確認に
失敗するとEnterを再送し得るため、現在は明示エラーにしている。

## 状態モデル

| `state` | 意味 | `command_gate` | 監視側の扱い |
| --- | --- | --- | --- |
| `waiting_choice` | AskUserQuestion、permission、plan approval等 | `refuse` | 即時に人間へ選択肢を転送 |
| `busy` | agent loop、tool、compactionが処理中 | `refuse` | 完了まで待つ |
| `input_pending` | composerに未送信の文字列あり | `refuse` | 上書きせず人間へ通知 |
| `queued_input` | 送信待ちキューあり | `refuse` | 重ねて注入せず通知 |
| `background` | 対話ループは停止したが登録task/processが生存 | `defer` | 新規割当先にはしない |
| `idle` | 空composer、阻害UIなし、process矛盾なし | `accept` | 割当候補にできる |
| `unknown` | capture欠損、hook/UI矛盾、未知process等 | `refuse` | 空き扱いせず全文確認 |
| `dead` | screen sessionなし | `refuse` | 再起動/除外を判断 |

呼び出し側は文字列の不在から状態を推測せず、`state == "idle"` かつ
`command_gate.decision == "accept"` のセッションだけを空きとして扱う。
`input_safe` はcomposer自体へ入力できるかという狭い情報であり、dispatcherの空き判定には
使用しない。たとえば `background` は `input_safe=true` でも仕事は残っている。

### composer候補表示の制約

Claude Code が composer に薄く出す候補表示は、実入力と同じ `❯` 行に現れる。GNU screen の
hardcopy は文字の色・属性を含まないため、read-only な `sc status` は両者を判別できない。
そのため非空composerは安全側で `input_pending` とし、DETAIL と JSON の
`tui.input.possible_prompt_suggestion` に候補表示の可能性を明示する。`sc cmd` も本文と異なる
文字列は利用者入力との競合を除外できないため削除しない。

## 判定情報と優先順位

1. 1回だけ取得したcurrent viewportから、choice widget、spinner、composerを同時判定する。
2. hookの `PreToolUse(AskUserQuestion)` / `PermissionRequest` で入力待ちを補強する。
3. `UserPromptSubmit` から `Stop` までをbusyとし、`Stop.background_tasks` と
   `session_crons` で対話終了と背景作業を分ける。
4. Claude配下のprocessを2回samplingし、安定して残る別PGIDを背景process候補にする。
5. 証拠が矛盾する場合は、もっとも都合のよい状態ではなく `unknown` へ倒す。

choiceは `❯ 1.` だけで決めず、兄弟optionと操作footerを同じviewportで要求する。
checkbox + `Submit` のmulti-selectも扱う。spinnerは旧表示
`✽ Smooshing… (8s · ...)` と現表示 `· ... (4m 55s)` のfixtureを持つ。

機械判定では `screen hardcopy -h` を使わない。`-h` はscrollback内の解決済みdialogを
拾うためである。履歴込みcaptureは下記フェイルセーフだけに限定する。

## hooks

`sc new` はrepo内の `config/wk-state-hooks.json` をClaude Codeの追加 `--settings` として
渡す。`~/.claude/settings.json` や別アカウントのsettingsは書き換えない。hookはstdinの
event JSONを `~/.local/share/wk-spawn/status/<name>.json` へatomicに保存し、stdoutを
出さず常に非ブロッキングで終了する。

状態ファイルは0600で、`session_id` と起動ごとの `launch_id` を `sc status` が照合する。
subagent内でもproject hooksが発火するため、`agent_id` 付きeventは親状態へ反映しない。

既存の稼働sessionには追加settingsが入っていないため、再起動までは
`hook.available=false` となる。この間もviewport/process判定は使えるが、正常idleの
confidenceは `medium` である。hooksを一時的に無効化する場合は次を使う。

```sh
WK_STATE_HOOKS=0 sc new <name> [dir]
```

## background processの限界

Claude Codeが登録したbackground shell/subagent/monitor等は `Stop.background_tasks` が
高確度の一次情報になる。process木は、hookが無い既存sessionとUI取りこぼしへの補助である。

任意の `nohup ... &` がdouble-forkしてPID 1へreparentされた場合、元のscreen/Claudeとの
関連はOS process treeから失われる。このケースまで絶対保証するには、背景起動を専用wrapper
経由に制約してledgerへ登録する必要がある。現在は未分類の子processを `idle` にせず
`unknown` とすることで、false-idleを防ぐ。

## 監視ポリシー

推奨poll間隔は30〜60秒。親monitorは前回の `state` と `screen.digest` を保持し、次を行う。

- `waiting_choice` / `input_pending` / `queued_input` / `unknown` / `dead` は即時通知する。
- attention状態が解消しない間は5分ごとに再通知し、通知済みだけを理由に黙らせない。
- 新規仕事は `idle + accept` にだけ割り当てる。`background` は別枠で進捗監視する。
- 30分ごとに状態に関係なく `sc capture <name> --history` を親へ転送し、機械判定の
  未知UI・hook欠落・parser driftを人間が発見できる経路を残す。
- 履歴captureやhook内のtool inputはcommand・パス等を含み得る。共有ログへ転送する場合は
  保存期間と閲覧範囲を制限する。

```sh
# 30分フェイルセーフ。通常判定にはこの出力を使わない。
sc capture project-b-11 --history
```

## 方式比較

| 方式 | コスト | 確実性 | 採否 |
| --- | --- | --- | --- |
| `sc cmd ""` の戻り文字列 | 低 | 低。副作用あり | 廃止 |
| hardcopy regexのみ | 低 | 中。UI driftと背景taskに弱い | fallback |
| hooksのみ | 中 | 中〜高。未送信draft/crashを見ない | 単独不可 |
| hooks + viewport + process | 中 | 高。矛盾を検出可能 | 推奨 |
| 30分ごとの履歴全文 | 低 | 発見はできるが遅い | 最終フェイルセーフ |

## JSON契約

top-levelは `schema_version`, `observed_at`, `sessions[]`。各sessionは `state`,
`confidence`, `attention_required`, `work_active`, `input_safe`, `reason_codes`,
`command_gate`, `tui`, `processes`, `hook`, `screen.digest` を持つ。通常の非idle状態も
exit 0であり、usage errorやclassifier内部エラーだけが非0となる。

screen全文とprocessのフルargvは既定JSONへ含めない。dialog prompt/options、draftの
最大240文字preview、background taskのhook情報は含むため、監視JSON自体も運用ログとして
適切に扱うこと。
