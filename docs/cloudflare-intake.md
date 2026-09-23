# Cloudflare受付API：実装と接続契約

更新：2026-09-22。Workers + D1用の受付APIを実装し、Miniflare/workerdのローカルD1で検証した。**検証用projectでクラウド配置・Mac接続を確認済み（[配置記録](cloudflare-deployment.md)）。Cron・本番launchdの有効化・Slack受信はまだ行っていない。Macランナーとの単発接続は[Mac接続CLI](mac-cloud-bridge.md)で実装・ローカルHTTP検証済み。** 全体は[現在地](current-state.md)を参照。

## 保存範囲

`cloudflare/intake/`に独立したNode開発環境を置く。Worker自体に外部依存・モデル呼出し・実験処理はない。D1にはTaskのGit参照、予定、状態、参照のrevision履歴、状態遷移履歴、Macからの完了受領記録を保存する。Task本文・コード・CSV・ローカルパス・実験出力は受け付けない。Task原本は[各研究リポジトリ](repository-tasks.md)に保存する。手動照合や完了のnoteは自動匿名化しないため、研究本文を貼らない。

受付用`INTAKE_TOKEN`とMac用`MAC_TOKEN`は別の32文字以上の秘密値。すべてのAPIがBearer認証を要求する。秘密値は環境のSecretに設定し、D1やアプリケーションログへ記録しない。許可projectは`ALLOWED_PROJECTS`、単一Macの識別子は`MAC_ID`。初期設定はprojectなし、公開URLなし、D1 IDは仮値で、実運用できない状態にしている。

## Task契約

POST `/v1/jobs`のJSONは以下のキーだけを許可する。本文と`repository`は含めず、Task相対パスと`code_commit`を含むschema 2を使用する。Mac側が許可済みcommitを照合し、そのcommitのGit内Taskを読み込む。`nightly task-reference`でこのJSONを生成できる。

```json
{
  "schema_version": 2,
  "job_id": "synthetic-20260923",
  "project_id": "synthetic",
  "scheduled_date": "2026-09-23",
  "kind": "nightly",
  "task_id": "task-1",
  "task_revision": 1,
  "task_path": "research/tasks/task-1.json",
  "code_commit": "0000000000000000000000000000000000000000",
  "not_before": "2026-09-23T01:00:00+09:00",
  "deadline": "2026-09-23T06:00:00+09:00",
  "weekly": false
}
```

予定日は開始時刻のJST日付に一致させる。期限は開始より後。IDは英数字・`_`・`-`で最大80文字、先頭は英数字。Taskパスは`research/tasks/Task-ID.json`、commitは完全な40桁SHA、JSON全体は16KiB以内。例のゼロSHAは実行用ではない。同じproject・JST予定日・kindは1件だけ登録できる。期限済みの新規依頼はHELDにする。

## API一覧

GET以外はPOST、Content-Typeは`application/json`。成功は200（新規登録のみ201）。不正入力400、未認証401、権限不足403、未存在404、競合409、容量超過413、形式不正415、設定・保存障害503。

| パス | 権限 | 本文と動作 |
|---|---|---|
| `/v1/jobs` | 受付 | Task参照を登録。同一内容の再送は既存を返す。内容や日次枠の衝突は409 |
| `/v1/jobs?project_id=...&after=...` | 両方 | 一覧。job_id順、50件、続きはnext_cursor |
| `/v1/jobs/:id` | 両方 | 現在のTask参照・状態・完了受領記録を取得。実行許可にはならない |
| `/v1/jobs/:id/revise` | 受付 | Task参照全体。未取得PENDINGのみ改訂可。revision増加必須、識別情報は変更不可 |
| `/v1/jobs/:id/claim` | Mac | `claim_id`（UUID）、`task_revision`。取得して試行トークンを返す。実行許可はfalse |
| `/v1/jobs/:id/start` | Mac | `attempt_token`、`task_revision`。CLAIMEDからRUNNINGへの更新成功時だけ実行許可true |
| `/v1/jobs/:id/heartbeat` | Mac | `attempt_token`、`phase`（RUNNING / REPORT_PENDING）。lease更新、取消時はstop_requested |
| `/v1/jobs/:id/finish` | Mac | `attempt_token`、`report`。下記の完了受領記録を保存 |
| `/v1/jobs/:id/cancel` | 受付 | `{}`。未開始を取消。実行中は取消要求を保持し、Macの停止報告を待つ |
| `/v1/recover` | 受付 | `{}`。期限切れの実行所有者をUNKNOWN、未取得をHELDにする |
| `/v1/jobs/:id/resolve` | 受付 | `note`。UNKNOWNをFAILEDに確定。旧プロセス停止とローカル証拠の照合が前提 |

`report`は`report_id`（UUID）、`outcome`、`local_attempt_id`、`evidence_sha256`（64桁小文字hex）、`note`（500文字以内）を必須にする。outcomeはCOMPLETED / FAILED / CANCELLED / HELD / UNKNOWN。同一トークン・同一reportの再送のみ冪等に受領する。異なるreportでの上書きは409。これはMacが申告した完了と証拠ハッシュの受領であり、Workerが実験結果やファイルを独立検証したことを意味しない。

## 二重実行を防ぐ契約

1. `claim_id`をMacの永続台帳へ先に保存する。claim応答が失われた場合、同じIDでのみ再送する。CLAIMEDの間だけ同一試行トークンを再取得できる。D1にはトークンのハッシュだけを保持する。
2. startの送信意図も永続化する。**startの実行許可trueを受領したその処理だけが1回起動できる。** 同じstartを再送してもtrueを返さない。start応答を失った場合やMacが途中で再起動した場合、RUNNINGのGET結果から起動を推測せず、UNKNOWNとしてローカル照合する。
3. leaseは60秒で終了期限を越えない。接続アダプターは余裕を持ってheartbeatを送り、通信断・取消・lease切れ・期限でCodexとDockerの停止を管理する。これらのプロセス制御はWorkerでは実行できない。
4. 全projectを通してCLAIMED / RUNNING / REPORT_PENDING / UNKNOWNは1件だけ取得可能。lease切れを次の取得権に変えず、UNKNOWNのまま新しい取得も止める。Macの更新要求に先立って期限切れを照合する。GETだけでは状態を回復しない。
5. `resolve`は旧プロセスの停止と証拠を人が確認してから行う。Workerにはその確認能力がない。FAILEDへ確定するだけで、自動再実行やPENDINGへの戻しは行わない。

取消は実行中プロセスを即時に止める命令ではない。開始と取消が近接した場合も、Mac側が取消を検知して停止する必要がある。MAC_TOKENの変更中は試行トークンの再取得ができなくなるため、未完了ジョブの照合を先に行う。503やタイムアウトでも直前の書込みが反映されている可能性があるので、別IDを発行して再実行しない。

## ローカル検証・起動

```sh
cd cloudflare/intake
npm ci
npm run check
npm test
```

テストは合成Taskのみを使い、実workerdとローカルD1を起動する。Cloudflare認証は不要。ループバック通信が必要。Wranglerと同じMiniflare版をlockfileで固定しており、現在のMiniflareは5系alpha、公開されている4系互換設定変換APIを使用している。更新時はテストを再実施する。

手動でAPIを操作する場合は、異なるランダム秘密値を`.dev.vars`のINTAKE_TOKEN / MAC_TOKENへ保存し、ローカル起動時だけ許可projectを指定する。`.dev.vars`と`.wrangler`はgit対象外。

```sh
npx wrangler d1 migrations apply research-os-jobs --local
npm run dev -- --ip 127.0.0.1 --var 'ALLOWED_PROJECTS:["synthetic"]'
```

本番IDへの置換、Secret登録、デプロイは今回の対象外。ローカル検証の成功はCloudflare無料枠、実ネットワーク断、Mac復帰や一晩の無人運用を検証した証拠ではない。

## 検証記録と次の作業

API結合テスト13件：登録重複・revision履歴、同時開始、project間排他、完了再送、lease切れと手動確定、取消、認証・入力制約、状態遷移、永続D1からの再起動、設定不足・保存障害、回復件数、開始予定と改訂制約、不正試行を確認。通信断は「書込み後の応答を利用せず再送する」形で検証し、実ネットワーク切断試験は未実施。

Macアダプターの永続台帳とclaim/start/heartbeat/finish接続を追加し、模擬ランナーとローカルAPIのHTTP結合を確認した。Git参照契約・本文拒否検査を含めNodeテストは15件。定期取得・launchd設定生成も[常駐手順](nightly-launchd.md)に追加済み。本番有効化と実機復帰検証は残っている。以後、本人とCloudflareアカウント・保存範囲を確定して配置、Cron・launchd・実機復帰検証へ進む。無料枠の利用量実測とバックアップ復元方針も未完了。

Task参照の登録・訂正・取消・照会は[受付操作CLI](intake-cli.md)を参照してください。

2026-09-22追記：検証用projectでクラウド配置と接続を確認した。上記のローカル検証時点以降の結果は[配置記録](cloudflare-deployment.md)を参照。
