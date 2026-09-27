更新：2026-09-27（Notion保存先をResearch Knowledgeへ切替）。研究全体の範囲は[対象研究](research-scope.md)、現在の配置状況は[現在地](current-state.md)を参照。以下の日時付き記録は各時点の履歴。

# Notion保存・Slack通知の連携

実装済みの `sync prepare` は、対応形式（DCLD尺度比較・自動実験・Daily）の最新版を検証し、配送先ごとの必要作業を返す。外部通信は行わない。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync prepare --notion-destination notion:research-knowledge --data-source-id 1e703e58-e494-80ff-911e-000b2b90ad56 --research-page-id 3e803e58-e494-8070-b1b3-f38f79a8b0ed --slack-destination slack:research
```

- `NOTION_DELIVERY_REQUIRED`: Notion接続で作成・更新と読み戻し検証が必要。送信前にOutbox.claimで対象event_idを取得し、成功はOutbox.finishに実ページIDと照合根拠を記録する。既存ページIDがあれば新規作成せず、そのページを検証して自動領域と機械管理プロパティだけを更新する。本人メモ・Review Statusを維持する。exportは初回作成用なので、そのままページ全体の置換に使わない。
- `SLACK_DELIVERY_REQUIRED`: 同一revision・snapshotのNotion保存確認済み。sync notifyで対象イベントだけを送信する。
- `DONE`: 両方配送済み。再送しない。
- `NEEDS_RECONCILIATION`: FAILED/UNKNOWN/IN_FLIGHTなど。自動再試行せず、送信先と旧処理を照合する。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync notify EVENT_ID --notion-destination notion:research-knowledge
```

`sync notify`は同じスナップショットのNotion成功記録とページIDを再確認し、Notionリンクを含むSlack通知を送る。別の待機イベントを代わりに送らない。Slackだけ失敗してもNotionは再保存しない。

2026-09-21時点: 全66テスト・lint・型検査成功。実DCLG rev1はDONEで再送なしを確認。定期タスクは未作成。ユーザーに15分ごとのCodexタスクと取り込み直後の同期の選択を確認中。前者は既存Notion接続を利用する対話型の定期処理、後者の完全なローカル実装にはNotion HTTP認証・アダプターが別途必要。

当時の定期化案は、取り込み済みDCLD尺度比較だけを対象としていた。これは当時の送信範囲であり、研究や現在のTask管理の範囲を限定しない。実験・新しい取り込み・AI分析は自動実行しない。Notion大学ワークスペースと既存data sourceを確認し、従来承認された集計値・評価条件・検査結果・定型レポートだけを保存する。元CSVと研究コードは送信しない。変更がなければ無通知とする。

## 登録直後の同期（採用方式）

ユーザーは定期実行ではなく登録直後の同期を選択。Notion RESTアダプターと取り込みCLIのフックを実装した。認証と有効化が完了するまでは外部送信しない。定期タスクは作成しない。

NotionのInternal connection（Research Agent）を保存先DBのあるワークスペースに作成し、コンテンツの読み取り・挿入・更新を付与する。保存先DB・関連先のResearch DB・研究ページを共有する。ユーザー情報・コメント権限は不要。トークンは次の非表示入力へ貼り付ける。現在の値は[Notionの保存先](notion-destination.md)を参照。

```sh
.venv/bin/researchctl --state-dir .research-os/state notion configure --data-source-id 1e703e58-e494-80ff-911e-000b2b90ad56
.venv/bin/researchctl --state-dir .research-os/state notion export dclg DCLG-2026-09-20-UNIT-COMPARISON --destination notion:research-knowledge --data-source-id 1e703e58-e494-80ff-911e-000b2b90ad56 --research-page-id 3e803e58-e494-8070-b1b3-f38f79a8b0ed
.venv/bin/researchctl --state-dir .research-os/state sync enable-immediate --notion-destination notion:research-knowledge --data-source-id 1e703e58-e494-80ff-911e-000b2b90ad56 --research-page-id 3e803e58-e494-8070-b1b3-f38f79a8b0ed --slack-destination slack:research
```

`notion export`は通信せず、配送先の別名とdata source・研究ページの対応を登録する。`enable-immediate`はその登録と一致する場合だけ有効化する。研究ページを含まない旧形式の`immediate-sync.json`は未設定として扱う。

以後、DCLGの取り込みコマンドがローカル保存を完了すると、同じプロセスでNotion→本文・表・プロパティの読み戻し検証→Slackの順に処理する。Mac上で取り込みコマンドが動いている間に実行する仕組みであり、実験終了やCSV作成の自動検知はしない。

NotionはAPI版2025-09-03を固定使用。2026-09-27以降は、同じ実験のページを配送台帳のページIDで特定し、新しいrevisionでは区切り線より上の自動レポートだけを置き換える（2026-09-28から。それまでは折りたたみ領域の中身）。区切り線より下の本人の欄、初回作成後のTitle・Explanation・Researchは更新しない（日付だけ更新）。Dailyでは夜間Codexの実装レポートHTMLを先頭に添付する（失敗しても本文は保存）。それ以前はProject ID / Experiment IDで検索し、revisionごとに追記していた。新規作成・本文追記・プロパティ更新は複数API操作となるため、途中失敗はUNKNOWNで止める。トークンや外部レスポンスのエラー本文をログに出さない。

同期未完了時は取り込みCLIが終了コード3を返すが、ローカル結果は保存済み。認証未設定なら設定後、以下で再開する。UNKNOWNは先に外部状態を照合する必要があり、再実行だけでは再送しない。

```sh
.venv/bin/researchctl --state-dir .research-os/state sync run dclg DCLG-2026-09-20-UNIT-COMPARISON
.venv/bin/researchctl --state-dir .research-os/state sync disable-immediate
```

notion.tokenは0600。バックアップは資格情報とimmediate-sync.jsonを含めないため、復元後は接続と有効化を再設定する。

2026-09-21: 全75テスト・lint・型検査成功。Notion HTTP作成・既存ページ追記・本文照合失敗・中断・本人メモ保持は模擬HTTPクライアントで検証。実Notionトークンは未設定で、HTTP経由の実サービス検証は未完了。

公式仕様: https://developers.notion.com/guides/get-started/internal-connections

### 現在の稼働設定

2026-09-27、保存先を個人ワークスペースの「Research Knowledge」DB（`notion:research-knowledge`）へ切り替え、登録直後同期を再設定した。既存DCLD rev1を新DBへ保存し読み戻しで照合（Slackは送信済みのため再送なし）。Slack Daily常駐サービスを再起動した。以下は旧設定の記録。

2026-09-21、Notion専用認証の保存とHTTP読取・既存プロパティの同値更新検証を完了し、登録直後同期を有効化。対象はnotion:research-homeとslack:research。既存DCLG rev1はDONEで再通知なし。以後DCLGの取り込みCLIから同期が呼ばれる。新規レポートの実サービスへの追記は次回の新しい取り込み時に行われる。

2026-09-21、ユーザー依頼の架空データで新規作成・revision更新も実サービス検証済み。検証ページは「【接続テスト・架空データ】Research Agent同期検証」。本人メモ・Review Statusを保持し、Slack通知が1回であることを確認。`.research-os/live-sync-check/result.json`に結果を保存。
