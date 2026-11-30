# Cloudflare配置・Mac接続の検証記録

実施：2026-09-22（JST）。受付APIをCloudflare Workers + D1へ初回配置し、Macから検証用Taskを登録・訂正、模擬Codex実行、Daily作成、完了報告まで確認した。

## 配置先

- URL：https://research-os-intake.yuheiyamada.workers.dev
- Worker：`research-os-intake`
- Worker version：`49b01803-4ebd-463e-b9d0-ed0078c5f0d6`
- D1：`research-os-jobs`、ID `04ea6709-cc3a-41b3-8deb-e435e20f8dff`、APAC
- 適用migration：`0001_jobs.sql`
- 配置設定：`cloudflare/intake/wrangler.jsonc` の `env.production`（2026-11-30 に `wrangler.production.jsonc` から統合）
- 許可project：`synthetic`だけ。Mac ID：`local-mac`
- Workers.dev有効、preview URL・observability無効。Cronなし。

`wrangler.jsonc` の最上位はローカル開発向けの未設定状態、`env.production` が本番の設定。本番配置・D1操作には必ず`--env production`を指定する（D1は`--remote`も付ける）。`env.production`の`name`は最上位と同じ`research-os-intake`にしてある。消すと`research-os-intake-production`という別のWorkerとして配置され、保存済みのSecretも引き継がれない。`vars`と`d1_databases`は最上位から引き継がれないため、本番側にもすべて書く。既存のポートフォリオWorkerは変更していない。

受付用・Mac用の異なるランダムSecretを配置時に設定した。ローカルの値はGit対象外の`.research-os/deployment/secrets.json`（ファイル0600、親ディレクトリ0700）に保存した。紛失すると同じ値はCloudflareから読み戻せないため、取り扱い・バックアップは別途管理する。秘密値は本書に記載しない。

## 確認結果

検証job ID：`cloud-smoke-20260922-231413`。Task本文・コードはMacの一時Gitリポジトリだけに置いた。D1にはGit参照・予定・状態・完了受領記録を保存した。

1. CLIで参照を登録し、同じJSONを再送して受付を確認。
2. Task revisionを2へ上げてcommitし、受付を訂正。
3. Macの`cloud-poll`経路でclaim / start / heartbeat / finishへ接続。
4. **実モデルを呼ばない模擬Codex**で合成変更とローカルDailyを生成。実研究のコード・CSVや実Docker実験は使用しない。
5. ローカル台帳はACK、クラウドはCOMPLETED。保存した完了受領記録もCOMPLETED。
6. 同じ実行要求を繰り返してACKを返し、再実行しないことを確認。
7. 完了後の取消はALREADY_TERMINAL。未完了ジョブは残っていない。
8. 認証なしは401、未許可project `dclg`は403を確認。

最初はPython標準User-AgentがCloudflareの入口で403 / error 1010となった。`ResearchOS/0.1`を送るようクライアントを修正。最初のjob IDが404かつ一覧が空であることを照会してから再検証した。

ローカル証拠は`.research-os/deployment/live-check-verified/`に保存。`checks.json`に各操作の結果、`fixture/`に検証用Gitリポジトリ・ローカル台帳・Daily等を保持する。最後の読み取り結果は`.research-os/deployment/verification.json`。検証用一時パスを含むため、保存物は実行再開用設定ではなく証拠として扱う。

再現スクリプトは`scripts/check_cloud_deployment.py`。これは外部に検証ジョブを書き込むため通常テストには含めない。テスト用の部品（`tests/`）を使うため、リポジトリのルートから `PYTHONPATH=tests .venv/bin/python scripts/check_cloud_deployment.py --base-url URL --secrets-file FILE --evidence-dir DIR` のように起動する。同じproject・JST日付には1件しか登録できない。再実施前に既存ジョブを確認し、応答不明時に別IDで再実行しない。

## 再配置

リポジトリのルートから：

```sh
cd cloudflare/intake
npx wrangler whoami
npx wrangler deploy --env production --dry-run
npx wrangler deploy --env production
```

通常の再配置ではCloudflareに保存済みのSecretを引き継ぐ。Secretの変更は未完了ジョブを照合した後に行う。

## 実研究projectの許可（2026-09-23）

本人の承認を得て`ALLOWED_PROJECTS`を`["synthetic", "dclg"]`へ変更し再配置した。同日、本人の希望で研究名に合わせ`["synthetic", "multilingual-embedding-geometry"]`へ改名・再配置した（Worker version `584db33a-0ccc-4837-99b2-bcc6aec6009b`）。旧`dclg-20260924`は取消済み（CANCELLED）で、`multilingual-embedding-geometry-20260924`（task-001）を登録した。以下は改名前の記録。Worker version `67a90dc1-75dc-4e72-82db-14d7e41fde4f`。Secret・D1は変更していない。最初の実研究ジョブ`dclg-20260924`（DCLG-001、01:00〜06:00 JST）を登録し、PENDINGを確認した。

## 残っている確認

2026-09-23に研究project（現ID `multilingual-embedding-geometry`）を許可し、本番launchdを有効化した。登録は朝に本人が`nightly enqueue`で行う方式とし、Cronによる自動登録は採用しない。Macのスリープ・再起動からの復帰と長時間通信断も実機確認が必要。

Workersアカウント設定のdefault_usage_modelは`standard`と取得されたが、これだけではFree/Paidの契約を判定できない。今回、契約変更やアップグレードは行っていない。無料枠の利用量実測と継続運用時の費用確認は未完了。
