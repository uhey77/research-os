# Taskの受付登録・訂正・取消

更新：2026-09-22。`nightly cloud-register / cloud-revise / cloud-cancel / cloud-show`を追加した。
Git内のTask本文はMacで照合し、受付へ送るのはschema 2の参照JSONだけ。
[Task原本の管理](repository-tasks.md)と[受付APIの契約](cloudflare-intake.md)を使用する。

## 準備

1. 研究リポジトリの`research/tasks/Task-ID.json`をcommitする。
2. [Mac接続設定](mac-cloud-bridge.md)の`projects`に研究リポジトリの絶対パスと完全なcommit SHAを指定する。
3. `nightly task-reference`で予定・期限を含む参照JSONを作成し、内容を確認する。
4. 接続先の受付用Secretに対応する`RESEARCH_OS_INTAKE_TOKEN`を環境変数に設定する。32文字以上、ASCII、空白なし。Mac実行用の`RESEARCH_OS_MAC_TOKEN`とは別の値を使う。

秘密値をコマンド引数、Git管理ファイル、Task本文には書かない。CLIはMac用トークンへフォールバックしない。
接続先はHTTPS origin、ローカル検証に限りloopback HTTPを許可する。HTTPリダイレクトと環境プロキシは使用しない。

## 操作

以下のパス・IDは例。`cloud-register`と`cloud-revise`は通信直前に参照のproject・commit・revisionとGit内Taskを照合する。JSONは16KiB以内。

```sh
researchctl nightly cloud-register /path/to/reference.json --config /path/to/cloud.json
researchctl nightly cloud-show multilingual-embedding-geometry-20260924 --config /path/to/cloud.json
researchctl nightly cloud-revise /path/to/revised-reference.json --config /path/to/cloud.json
researchctl nightly cloud-cancel multilingual-embedding-geometry-20260924 --config /path/to/cloud.json
```

登録・訂正成功の`status: ACK`は受付の応答確認を意味する。実行結果は`remote_status`で確認する。予定を過ぎた登録は`HELD`になる場合がある。

**登録すると、接続済みのMacポーラーが予定時刻以降に取得できる。** このCLI自身はCodexを起動しないが、稼働中のポーラーがある接続先では実行につながる操作である。

訂正は同じjob ID・project・予定日・kind・Task IDを保持する。Taskのrevisionを増やし、本文をcommit、ローカル許可SHAを更新して新しい参照JSONを作る。受付が未取得の`PENDING`かつ期限内の場合だけ変更できる。取得と訂正が競合した場合、APIの409を受け取り、変更成功とは扱わない。

`cloud-show`はGETのみ。取消・照会は古いcommitをローカルで許可し続ける必要はないが、設定の許可projectに含まれるジョブだけを扱う。

## 朝の登録（nightly enqueue）

> 2026-09-24から、夜間の定期取得はSlack Dailyの「登録」で入れたTaskだけを実行する（[Slack Daily](slack-daily.md#dailyで登録したtaskだけを実行する)）。このCLIで登録したTaskは受付APIには入るが、定期取得では実行されない。

2026-09-23追加。毎晩の運用では、朝にDailyを確認して次のTaskを決め、その場で今夜の枠へ登録する。夜間にTaskを自動選択する機能は設けない。登録しなかった夜は何も実行しない。

1. Dailyと`changes.patch`を確認し、採用する変更を研究リポジトリへ取り込んでpushする。
2. 次のTaskを`research/tasks/task-00N.json`にcommitしてpushする。訂正時は`task_revision`を増やす。
3. 今夜の枠へ登録する。

```sh
export RESEARCH_OS_INTAKE_TOKEN=...   # 受付用Secret。コマンド引数には書かない
.venv/bin/researchctl --state-dir .research-os/state nightly enqueue task-00N \
  --config .research-os/deployment/bridge.json --dry-run   # 内容確認
.venv/bin/researchctl --state-dir .research-os/state nightly enqueue task-00N \
  --config .research-os/deployment/bridge.json
```

`enqueue`は`git fetch origin`後に`origin/main`の完全なSHAを解決し、Git内Taskを照合してから接続設定の許可commitを更新する。次に来る01:00〜06:00 JSTを予定・期限とし、`--project-id`を省略すると接続設定の`projects`に登録された唯一のproject（現在は`multilingual-embedding-geometry`）を使い、複数あれば指定を求める。job IDは`multilingual-embedding-geometry-YYYYMMDD`（予定日）。送信した参照JSONは`STATE/intake/JOB_ID/`に保存する。

- 未登録なら登録、同じ内容なら再送として既存状態を返す。
- 同じ夜に同じTaskの新revisionを送ると、受付がPENDINGの場合だけ訂正する。別Taskへの差し替えは拒否する。
- `--commit`でSHAを直接指定、`--ref`で別の参照、`--no-fetch`でfetch省略、`--start`/`--deadline`で時刻変更、`--weekly`で週次振り返りを付ける。

## 取消の結果

| cancel_effect | 意味 |
|---|---|
| CANCELLED | 受付で取消状態を確認した |
| STOP_REQUESTED | 実行中・報告待ち・UNKNOWNに取消要求を記録。Macの停止確認はまだ必要 |
| ALREADY_TERMINAL | すでにCOMPLETEDまたはFAILED。完了済みの作業は取り消さない |

取消は実プロセスの停止完了を保証しない。`UNKNOWN`の照合は[Mac接続手順](mac-cloud-bridge.md)に従う。

## 通信失敗・再送

タイムアウト、HTTPエラー、不正な応答は終了コード1。HTTPステータス以外の外部エラー本文・秘密値は表示しない。変更要求の後に応答を確認できなかった場合は、受付で変更済みの可能性を表示する。

まず`cloud-show`で同じjob IDを確認する。再送は**同じ操作・同じjob ID・同じ参照JSON**で行う。同じ登録・訂正内容の再送は既存状態を返し、取消も繰り返せる。応答不明のまま新しいjob IDを発行しない。訂正済みジョブへ古い登録JSONを送ると競合するため、照会結果を確認する。

自動再送やローカルの送信台帳は設けていない。送信した参照JSONを保存しておく。API側の同一内容判定・revision履歴が重複書込みを防ぐ。

## 検証範囲

PythonでGit照合・送信内容・応答喪失後の再送・取消状態・認証分離・CLI出力を検証。ローカルWorkers/D1とのHTTP結合では、CLIで登録、同一内容の再送、revision 2への訂正、照会、取消を確認した。別経路では訂正後の参照を模擬Codexが実行してDailyまで完了することを確認した。

Cloudflareへの配置と検証用Taskの接続は[実機記録](cloudflare-deployment.md)の通り確認済み。実研究Task登録、本番launchd有効化は未実施。次は最初の実行Task・予定・予算の確定が必要。
