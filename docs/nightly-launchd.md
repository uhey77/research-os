# 定期取得とlaunchd

2026-09-22追加。[現在地](current-state.md) / [Mac接続設定](mac-cloud-bridge.md)

定期取得の`nightly cloud-poll`、LaunchAgent生成の`nightly launchd-write`、launchd用の実行入口を実装した。実際のMacのlaunchdから、空のローカル受付を2回取得してIDLEとなることを確認済み。検証用LaunchAgentは解除した。**研究用の本番常駐は未登録・未有効化。クラウドAPIの配置、接続先と保存範囲の確定が先に必要。**

## 定期取得の動作

- 1回の呼出しで実行するジョブは最大1件。JSTの当日、開始時刻以降、期限内のPENDINGから開始時刻・ID順に選ぶ。
- 過去日や期限切れの待機ジョブは実行しない。元のTaskを自動集約・改訂する機能はなく、次の依頼は本人が整理する。
- 一覧取得後にTaskが変更された場合は取得を止め、次の周期で最新内容を確認する。ページングはprojectごとに最大10ページ、許可projectは最大16件。上限・不正応答時は途中の候補を実行しない。
- FINISH_PENDINGがあれば、保存済み完了報告だけを再送する。中断した接続はUNKNOWNで止め、別ジョブも実行しない。ローカルの実行中・未照合ジョブも新規取得を止める。
- 同じstateのプロセス間ロックを使用する。実行中に別の取得処理が動いても、その実行を復元失敗と誤認してUNKNOWNにしない。

単発で取得を確認する場合は、既存のMac接続設定と環境変数`RESEARCH_OS_MAC_TOKEN`を使用する。このコマンドは実行可能なジョブがあれば実Codexを起動する。

```sh
.venv/bin/researchctl --state-dir STATE nightly cloud-poll \
  --config /absolute/bridge.json --subscription-only-confirmed
```

## LaunchAgentの生成

常駐側はログインシェルの環境変数に依存せず、本人所有で他ユーザーからアクセスできない秘密値ファイルを読む。ファイルにはMAC_TOKENの値だけを保存し、権限を0600にする。symlinkは拒否する。秘密値はplistへ埋め込まず、Codexの環境変数にも渡さない。

```sh
chmod 600 /absolute/mac-token
.venv/bin/researchctl --state-dir /absolute/STATE nightly launchd-write \
  --config /absolute/bridge.json --token-file /absolute/mac-token \
  --codex /absolute/path/to/codex --subscription-only-confirmed \
  --output /absolute/com.research-os.nightly.plist
plutil -lint /absolute/com.research-os.nightly.plist
```

生成するlabelは`com.research-os.nightly`。既存のplistを上書きしない。実験接続は必要な場合だけ`--run-experiments`で有効化する。追加クレジット・自動購入の無効確認と、研究対象・時間・CPU・メモリ・配送設定の確認は[ローカル実行手順](nightly-local-runner.md)に従う。

生成したplistは60秒周期、ログイン後のRunAtLoad、KeepAliveなし。1回の取得処理がジョブ終了まで監視するため、毎分Codexを追加起動する設定ではない。Python仮想環境とCodexの絶対パスを記録する。プロジェクト・仮想環境を移動したら再生成する。

## 本番を有効化する段階の操作

以下は接続先・対象・時刻・保存範囲を確定し、実接続を確認した後の操作。今回これらは実行していない。

```sh
# 確認済みplistをLaunchAgentsへ配置した後に登録
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.research-os.nightly.plist"
launchctl print "gui/$(id -u)/com.research-os.nightly"

# 停止。実行中ならランナーに終了要求を渡す
launchctl bootout "gui/$(id -u)/com.research-os.nightly"
```

bootout時のSIGTERMは既存ランナーの中断処理に渡し、プロセス停止・台帳記録を試みる。強制終了、Mac電源断、停止タイムアウトでは停止を保証できない。UNKNOWNの照合手順は[Mac接続CLI](mac-cloud-bridge.md)を参照。

状態は`STATE/service-status.json`に時刻とともに上書き保存する。IDLE、ACK、FINISH_PENDING、UNKNOWN、BLOCKED、ERRORを確認できる。詳細な実行結果は`nightly show JOB_ID`。通常の空振りではログを追記しない。Python起動前の問題は`STATE/service-logs/launchd.err.log`とlaunchctlの終了コードで確認する。

Macがスリープ中に処理を動かしたり、強制的に起こしたりする設定は追加していない。GUIユーザーのLaunchAgentなので、ログイン前に動くシステムdaemonではない。Docker Desktopの起動、長時間スリープ、再起動後の挙動は、実際の運用環境で別途確認する。

## 検証記録

- 定期取得・秘密値・plistのPythonテスト14件成功。全体172件中171件成功、実Docker専用1件スキップ。
- 実Macの一時LaunchAgentから空のloopback受付へ2回HTTP接続し、IDLEを確認。検証時だけ周期を2秒へ短縮した。本番用生成値は60秒のまま。
- 検証後、一時LaunchAgentの解除と登録が残っていないことを確認。実Codex・実Dockerは起動していない。
- 実機のスリープ・再起動・電源断検証は未実施。既存の壁時計期限・中断台帳テストと区別する。

再現用スクリプトは`scripts/check_launchd_poll.py`。一時LaunchAgentとローカルHTTPサーバーを使用して後始末する。通常のユニットテストはlaunchdを変更しない。

## メール用launchdの削除記録

本人の依頼により、`com.pepushi.mail-assistant`をlaunchctl bootoutで登録解除し、`~/Library/LaunchAgents/com.pepushi.mail-assistant.plist`を削除した。元の設定はログイン時と1800秒周期で`/Users/yuhei/Developer/mail-assistant/scripts/run_mail_pipeline.sh`を起動するもの。削除時はnot runningだった。

操作後、plistが存在しないこととサービス登録がないことを確認した。メール用プロジェクトやメールデータ、ログは削除していない。
