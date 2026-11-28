# system LaunchDaemon と sc-spawner

`install.sh --render-only <dir>` は system 用テンプレートも出力する。system LaunchDaemon は GUI ログイン前にも起動できるが、Aqua セッションを持たないため Keychain へのアクセスは未検証である。必要に応じて出力した plist を確認して管理者が登録し、起動したセッションの認証を検証する。

GUI ログイン中の利用には、通常の `com.example.sc-spawner.plist.template` を使う LaunchAgent を推奨する。
