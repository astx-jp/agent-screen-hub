# 旧世代窓の検知と入れ替え (sc stale)

GUI ログアウト/再ログインを跨いで残った wk 窓は、既に消えた監査セッション(asid)に属し、
launchd / Keychain に届かない。窓内の長時間動く claude 本体は Login expired から回復しない
(同じ窓で新しく起動した `claude -p` は通る)。窓を作り直せば新しい asid になる。

## 仕組み

- `sc new` が窓を起動した直後に、その screen サーバーが継承した asid を
  `~/.local/share/wk-spawn/asid/<PID>.wk-<name>.asid` に記録する(失敗しても起動は止めない)。
- 現在のログインの asid は `launchctl print gui/<uid>` の `handle`。記録と違う窓が「旧世代」。
- asid の取得は root 不要: python ctypes の `getaudit_addr` の offset 36 の int32。

## コマンド

| コマンド | 動作 |
| --- | --- |
| `sc ls` | 旧世代窓の行末に `[STALE-GEN asid=… gui=…]` を付ける |
| `sc stale` | 旧世代窓を一覧(状態 idle/busy/pending-choice 付き)。窓には触らない |
| `sc stale --probe` | 記録の無い窓(この機能の導入前に起動した窓)を、一時窓を足して測り記録する。claude には入力しない。Attached の窓は触らない |
| `sc stale --apply` | idle の旧世代窓だけ `sc restart`(sid で resume するので会話は保たれる)。busy / 選択待ちは表示のみ |
| `sc stale --only <name>` | 対象を 1 窓に限定(検証用) |

`WK_STALE_EXCLUDE="a,b"` で自動入れ替えから除外する論理名を指定できる。実行中の自分自身の窓も除外される。

## 自動実行

`launchagents/com.example.sc-stale-sweep.plist.template`(`sc stale --probe --apply`)。
`RunAtLoad`(= GUI 再ログイン直後)と 15 分間隔で動く。gui/<uid> ドメインの LaunchAgent なので
常に「今の」ログイン世代で動き、busy だった窓は次回以降の idle を待つ。

## 注意

- `sc restart` は `sc-req` 経由で spawner が新窓を起動する。asid の記録は spawner が実行する
  `sc new` に入っている必要があるため、本機能のデプロイ後に起動/再起動した窓から記録が付く。
- 記録の無い窓は `unknown`(誤って入れ替えない)。導入直後は一度 `sc stale --probe` で埋める。
