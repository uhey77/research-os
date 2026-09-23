更新：2026-09-23。研究全体の範囲は[対象研究](research-scope.md)、現在の配置状況は[現在地](current-state.md)を参照。以下の日時付き記録は各時点の履歴。

# Notion保存・Slack通知の連携

実装済みの `sync prepare` は、対応形式（DCLD尺度比較・自動実験・Daily）の最新版を検証し、配送先ごとの必要作業を返す。外部通信は行わない。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync prepare --notion-destination notion:research-home --data-source-id 9ab50b03-0517-4dbd-8336-99ad73366e7a --slack-destination slack:research
```

- `NOTION_DELIVERY_REQUIRED`: Notion接続で作成・更新と読み戻し検証が必要。送信前にOutbox.claimで対象event_idを取得し、成功はOutbox.finishに実ページIDと照合根拠を記録する。既存ページIDがあれば新規作成せず、そのページを検証して自動領域と機械管理プロパティだけを更新する。本人メモ・Review Statusを維持する。exportは初回作成用なので、そのままページ全体の置換に使わない。
- `SLACK_DELIVERY_REQUIRED`: 同一revision・snapshotのNotion保存確認済み。sync notifyで対象イベントだけを送信する。
- `DONE`: 両方配送済み。再送しない。
- `NEEDS_RECONCILIATION`: FAILED/UNKNOWN/IN_FLIGHTなど。自動再試行せず、送信先と旧処理を照合する。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync notify EVENT_ID --notion-destination notion:research-home
```

`sync notify`は同じスナップショットのNotion成功記録とページIDを再確認し、Notionリンクを含むSlack通知を送る。別の待機イベントを代わりに送らない。Slackだけ失敗してもNotionは再保存しない。

2026-09-21時点: 全66テスト・lint・型検査成功。実DCLG rev1はDONEで再送なしを確認。定期タスクは未作成。ユーザーに15分ごとのCodexタスクと取り込み直後の同期の選択を確認中。前者は既存Notion接続を利用する対話型の定期処理、後者の完全なローカル実装にはNotion HTTP認証・アダプターが別途必要。

当時の定期化案は、取り込み済みDCLD尺度比較だけを対象としていた。これは当時の送信範囲であり、研究や現在のTask管理の範囲を限定しない。実験・新しい取り込み・AI分析は自動実行しない。Notion大学ワークスペースと既存data sourceを確認し、従来承認された集計値・評価条件・検査結果・定型レポートだけを保存する。元CSVと研究コードは送信しない。変更がなければ無通知とする。

## 登録直後の同期（採用方式）

ユーザーは定期実行ではなく登録直後の同期を選択。Notion RESTアダプターと取り込みCLIのフックを実装した。認証と有効化が完了するまでは外部送信しない。定期タスクは作成しない。

NotionのInternal connectionを大学アカウントのワークスペースに作成する。名前はResearch Agent、コンテンツの読み取り・挿入・更新を付与し、対象の「実験結果」DBを共有する。ユーザー情報・コメント権限は不要。トークンは次の非表示入力へ貼り付ける。

```sh
.venv/bin/researchctl --state-dir .research-os/state notion configure --data-source-id 9ab50b03-0517-4dbd-8336-99ad73366e7a
.venv/bin/researchctl --state-dir .research-os/state sync enable-immediate --notion-destination notion:research-home --data-source-id 9ab50b03-0517-4dbd-8336-99ad73366e7a --slack-destination slack:research
```

以後、DCLGの取り込みコマンドがローカル保存を完了すると、同じプロセスでNotion→本文・表・プロパティの読み戻し検証→Slackの順に処理する。Mac上で取り込みコマンドが動いている間に実行する仕組みであり、実験終了やCSV作成の自動検知はしない。

NotionはAPI版2025-09-03を固定使用。既存の実験ページをProject ID / Experiment IDで確認し、新しいrevisionのレポートを折りたたみ領域へ追記する。古いレポートを履歴として残す。本人メモ、既存タイトル、Review Statusは更新しない。新規作成・本文追記・プロパティ更新は複数API操作となるため、途中失敗はUNKNOWNで止める。トークンや外部レスポンスのエラー本文をログに出さない。

同期未完了時は取り込みCLIが終了コード3を返すが、ローカル結果は保存済み。認証未設定なら設定後、以下で再開する。UNKNOWNは先に外部状態を照合する必要があり、再実行だけでは再送しない。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync run dclg DCLG-2026-09-20-UNIT-COMPARISON
.venv/bin/researchctl --state-dir .research-os/state sync disable-immediate
```

notion.tokenは0600。バックアップは資格情報とimmediate-sync.jsonを含めないため、復元後は接続と有効化を再設定する。

2026-09-21: 全75テスト・lint・型検査成功。Notion HTTP作成・既存ページ追記・本文照合失敗・中断・本人メモ保持は模擬HTTPクライアントで検証。実Notionトークンは未設定で、HTTP経由の実サービス検証は未完了。

公式仕様: https://developers.notion.com/guides/get-started/internal-connections

### 現在の稼働設定

2026-09-21、Notion専用認証の保存とHTTP読取・既存プロパティの同値更新検証を完了し、登録直後同期を有効化。対象はnotion:research-homeとslack:research。既存DCLG rev1はDONEで再通知なし。以後DCLGの取り込みCLIから同期が呼ばれる。新規レポートの実サービスへの追記は次回の新しい取り込み時に行われる。

2026-09-21、ユーザー依頼の架空データで新規作成・revision更新も実サービス検証済み。検証ページは「【接続テスト・架空データ】Research Agent同期検証」。本人メモ・Review Statusを保持し、Slack通知が1回であることを確認。`.research-os/live-sync-check/result.json`に結果を保存。
