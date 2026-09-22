# Macランナーと受付APIの接続

2026-09-22更新。Task原本は[研究リポジトリで管理](repository-tasks.md)する。[現在地](current-state.md) / [受付API契約](cloudflare-intake.md)

`nightly cloud-run`で、受付APIのジョブを1件取得し、既存のMacランナー、ローカルDaily、完了報告へつなぐ。ローカルWorkers・D1と模擬CodexのHTTP結合を確認済み。定期取得とlaunchd設定生成は[常駐手順](nightly-launchd.md)として追加済み。クラウド配置、本番常駐有効化、実機の再起動・スリープ復帰は未実施。

## 設定と実行

設定ファイルには許可するprojectとローカルリポジトリの固定commitを記載する。受付APIのTaskから任意のパスや実行コマンドを選ばせない。以下のパス・SHAは例なので、そのままでは実行できない。

```json
{
  "base_url": "http://127.0.0.1:8787",
  "mac_id": "local-mac",
  "projects": {
    "synthetic": {
      "repository": "/absolute/path/to/repository",
      "code_commit": "0000000000000000000000000000000000000000"
    }
  }
}
```

`base_url`はHTTPSのoriginのみ。ローカル検証ではloopback HTTPを許可する。URL内の認証情報、パス、queryは拒否し、HTTPリダイレクトや環境変数によるproxy転送を行わない。

API側のMAC_TOKENと同じ秘密値を`RESEARCH_OS_MAC_TOKEN`環境変数に設定する。秘密値を設定JSONやコマンド引数に記載しない。Codexの子プロセスにはこの環境変数を渡さない。受付用INTAKE_TOKENをMac接続処理へ渡す必要はない。

```sh
.venv/bin/researchctl --state-dir STATE nightly cloud-run JOB_ID \
  --config /absolute/bridge.json --subscription-only-confirmed
```

このコマンドは実Codexを起動する。`--subscription-only-confirmed`は、追加クレジット・自動購入が無効であるという本人確認を表し、自動でアカウント設定を確認する機能ではない。`--codex`で信頼する実行ファイルを指定できる。実験まで接続する場合だけ`--run-experiments`を追加し、既存autonomyの対象・予算・配送設定も確認する。Dailyはこのコマンドから公開しない。実験経由の既存配送設定の扱いは[ローカルランナー](nightly-local-runner.md)を参照。

初回はAPIからschema 2のTask参照を取得し、Macの許可commitと照合してGit内のTask本文を読む。原本は`research/tasks/Task-ID.json`。本文入りのクラウドschema 1は拒否する。同名のローカルジョブがあれば自動で紐付けない。開始予定より前、期限後、許可project外では取得・実行しない。

## 記録と再送

Macの`state.sqlite3`に接続台帳`cloud_bridge`を追加し、接続先・確定Task・claim ID・開始送信意図・完了報告と証拠を保存する。DBファイルは0600。試行トークンは再送に必要なためローカル台帳に保持するが、CLI出力やTask本文・完了reportの要約には含めない。所有権を確認するAPI要求では試行トークンを使用する。証拠の本体はローカルに残し、ハッシュと最小限の受領情報を送る。

| 接続状態 | 意味・次の操作 |
|---|---|
| RESERVED | claim前の記録。ここで中断したら自動再開しない |
| START_INTENT | start送信前に記録済み。応答不明でも再送・起動しない |
| RUNNING | このプロセスが開始許可を受領し監視中 |
| FINISH_PENDING | 実行は終わり、完了報告の受領が未確認。同じcloud-runで保存済み報告だけ再送 |
| ACK | 完了受領または手動照合済み。同じcloud-runを呼んでも再実行しない |
| UNKNOWN | 開始応答不明、通信断、中断等。旧プロセスと両台帳の照合が必要 |

`status`は接続処理の状態で、研究課題の完了とは別。`local_outcome`に実行結果を表示する。FINISH_PENDING・UNKNOWN、または実行結果がFAILED / CANCELLED / HELD / UNKNOWNならCLIは終了コード2を返す。ローカルの詳細は`nightly show JOB_ID`で確認する。

開始許可を得た後のジョブだけ既存ランナーへ渡す。実行中は10秒間隔でheartbeatを送り、通信失敗・取消・lease不整合があれば停止要求を保持する。別スレッドで監視するため、clone準備やDaily作成中もleaseを更新する。実行監視は経過時間と壁時計の両方を使い、復帰時に期限切れを検知する。

接続処理が中断しても、次回はRESERVED / START_INTENT / RUNNINGから再起動しない。claim応答の再取得も自動化せず、保守的にUNKNOWNで止める。完了報告の再送では、保存済み証拠ハッシュ・接続先・受領内容を照合する。変更した設定で別のAPIへ試行トークンを送らない。

プロセス間ロックとローカル夜間台帳で同時起動を防ぐ。未照合・未送信の接続がある間は、新しい接続ジョブと通常の`nightly run`の取得も止める。クラウド管理ジョブをローカル実行へ迂回させない。

## UNKNOWNの手動照合

1. 元のMacのCodex・子プロセス・Dockerの停止と成果物を確認する。別コピーのstateを新規運用に使わない。
2. ローカルがUNKNOWNなら、既存の`nightly resolve JOB_ID --note '確認内容'`で確定する。
3. 受付権限でクラウドの状態を照合する。実行所有権が期限切れなら`/v1/recover`、UNKNOWNなら`/v1/jobs/:id/resolve`へ停止・照合記録を渡す。未開始ならcancelする。Mac用資格情報ではこれらの受付操作はできない。
4. クラウドがFAILED / CANCELLED / HELD、ローカルも終端状態であることを確認して、接続の保留を解除する。

```sh
.venv/bin/researchctl --state-dir STATE nightly cloud-resolve JOB_ID \
  --config /absolute/bridge.json --note '元プロセス停止と両台帳・証拠を確認済み'
```

`cloud-resolve`は両台帳のTaskと状態を読み戻すが、実プロセスの停止を自動証明するものではない。照合は本人の確認が前提。古いTaskをPENDINGへ戻さず、再実行には新しい依頼を使う。ACK済みなら再度解除する必要はない。

通常のバックアップに接続台帳も含まれる。復元した台帳から開始要求は再実行しない。FINISH_PENDINGの再送は保存時点の完了証拠の受領確認だけを行い、復元後の新たな実行を報告するものではない。バックアップにも試行トークンが含まれるため、本人管理の保存先に置く。

## 検証と残り

- Python接続テスト16件：実プロセスの模擬Codex→Daily、claim/start応答喪失、完了再送、取消・revision不一致、排他、再起動相当の台帳再読込、通信断停止、壁時計による期限検査、手動照合、秘密値・設定・証拠の検査。
- Node側15件：API・本文拒否・参照保存、Python接続処理→実ローカルWorkers/D1→Git内Task→模擬Codex→Daily→完了受領のHTTP結合を確認。
- 実Codex利用、実Docker実験、クラウド配置、外部投稿は今回実施していない。

再現にはPythonの開発環境と`cloudflare/intake`で`npm ci`が必要。`npm test`のHTTP結合テストはリポジトリの`.venv/bin/python`を使用する。補助スクリプト`check_cloud_bridge.py`はテスト専用で、単独の本番実行コマンドではない。

定期取得とlaunchd設定生成を追加し、一時LaunchAgentの起動を実Macで確認した。次は本番API接続とMac復帰の実機照合を進める。実際の常駐有効化、Cloudflare配置、本研究のTask・時刻・予算確定と長時間検証はその後に行う。
