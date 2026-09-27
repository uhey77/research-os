# 実装状況と履歴

**現在の機能一覧・未実装部分・次の作業は[現在地](current-state.md)を参照してください。** 本書は日付ごとの履歴を保持しており、過去の「未実装」「次に必要」の記述は現在の状態を表しません。

## Dailyの実験前・実験後の分離（2026-09-22）

夜間Dailyで、実験前のCodexメモを参考欄へ分離し、実験後の状態・検証済み数値・出典を別欄へ表示。実験後のAI考察は未実施と明記し、NotionのAnalysis Statusにも反映する。nightly report --refreshを追加し、保存済み合成データのDailyを旧版を残してrevision 2へ更新。再実行・外部投稿なし。通常テスト142件中141件成功、実Docker専用1件skip。[表示と再生成の手順](daily-report-phases.md)を参照。

## 実Codexと実Dockerの接続確認（2026-09-22）

本人の許可後、Docker Desktopを起動し、独立stateで実Codexの仕様準備→実Dockerの合成実験→結果収集→ローカルDailyまで成功。合成値3.0、VALID、実験・ジョブともCOMPLETED、隔離検査・元ファイル保持・Dailyの冪等性・外部配送0件を確認。新規検証スクリプトの整形・lint・型検査成功。DailyのAI考察には実験前の記述が残る制約を記録。[接続検証記録](nightly-docker-live-check.md)を参照。

## 実Codexによる合成Task確認（2026-09-22）

本人が追加クレジット・自動購入の無効を確認後、実Codexで合成READMEの編集からローカルDailyまで検証。初回に見つかった最終JSONの空配列制約の不整合を修正し、新しい検証環境で成功。元の未commit編集・untrackedファイル・HEADを保持し、実験と外部投稿は行っていない。通常テスト138件中137件成功、実Docker専用1件skip。[実機検証記録](nightly-live-check.md)を参照。

## 第1段階：夜間ジョブとローカルCodex実行（2026-09-22）

本人が第1段階を選択。夜間ジョブ台帳、Task revision、二重取得防止、期限・取消・UNKNOWN、独立cloneでのCodex起動、JSONL・最終出力・差分の保存、実験ハーネスとの対応、Daily、バックアップを追加。実Codexの研究作業と本運用は未実施。[操作と制約](nightly-local-runner.md)を参照。通常テスト137件中136件成功、実Docker専用1件skip。

基礎設計：[Research OS v2](research-os-v2-local-first-design.md)。最新の運用方針は[夜間実行と朝のレビュー](autonomous-workflow.md)を優先する。
以下は実装の進捗であり、設計の完成条件を変更するものではありません。

## 最新の実装（2026-09-22）

Dockerハーネスによる自動実験、日次の時間予約、出力収集、Dailyと自動実験のNotion/Slack同期を追加。架空データの実プロセスで一周を確認した。Daily定期タスクはPAUSED、本運用の実行設定は未有効。詳細は[運用手順](autonomy-operations.md)。

## 最新の方針

本人はCloudflare無料枠による受付・時刻管理と、Mac上のサブスク認証Codexによる夜間1回の作業・朝のDaily確認を選択した。有料API・追加クレジットへの自動切替は行わない。Weeklyは週1回の夜間ジョブに組み込む。MacのCodexランナーはローカルCLIとして実装済み。Cloudflare受付、Slack依頼受信、Macの自動復帰処理は未実装。[実装計画](nightly-implementation-plan.md)に順序と受け入れ条件を記載。正確な時刻・研究範囲・予算は未確定で、本運用はまだ有効化していない。

## 現在利用できる運用（2026-09-21更新）

本人が実験を手動で起動する方式を採用。専用OSアカウント・無人実験は今回の対象外。DCLG登録直後のNotion保存・Slack通知は設定済みで、架空データで新規作成と更新も検証済み。次の新しい実験結果はまだないため、[登録手順](manual-workflow.md)を整備した。既存DCLG専用形式以外の同期には追加対応が必要。

以下の各節には過去時点の進捗を含む。現在の方針は先頭の「最新の方針」を優先する。

## Phase 0：対象と入出力を確認

リポジトリの初期状態は設計書のみでした。ユーザーからDCLG研究リポジトリの場所が指定されました。
実行コード・既存結果・依存定義を読み、最新実験の候補を確認しました。詳細は[DCLG調査記録](dclg-discovery.md)にあります。
ユーザーが2026-09-20のDCLG比較4条件を選択し、保存済み結果を取り込みました。実行資源の実測と外部API利用の網羅確認は未実施です。
既存コードの移動・変更や実験実行はしていません。

## 共通基盤

独立した過去結果取り込み形式としてJSON形式v1を実装しました。
設計書6.3の実行仕様v2とは分離しています。DCLGの保存済み比較専用アダプターも実装しました。

| 項目 | 実装と検証範囲 | 残る作業 |
|---|---|---|
| A22 過去の結果 | DCLG実データ4条件を取り込み、出典バイト列・SHA-256・元の場所・取り込み日時を保持。承認参照はnull | 他の研究形式への対応 |
| A16 数値検査 | 汎用形式の数値検査に加え、DCLGのモデル・正規化条件・評価単位・検定条件を分離し、元表と照合 | 他の研究の評価方法への対応 |
| A08 AI無効時の記録 | LLM非依存の定型レポートを生成 | 将来のAI考察失敗経路 |
| 11.4 保存・再処理 | 一時ディレクトリで成果物確定後、SQLite登録。同一内容の再取り込みは冪等。保存後DB登録前の中断は照合 | 電源断の実機耐久試験・完全な復旧運用 |
| 9.4 context | 保存済み結果を検証後に文脈ファイルを生成。未取得メモを明記 | 本人の研究計画・判断の取り込み |
| A21 バックアップ | SQLite backup APIで取り込み・配送台帳を保存し、対応する成果物を複製。ハッシュ検査後に別の保存先へ復元。未完了の配送はUNKNOWNに戻す | 実運用の保存先・今後追加する実行台帳の対応 |
| A07・A18 配送基盤 | 配送先別outbox、外部ID対応、同時取得防止、失敗時の明示的再試行、UNKNOWN照合、旧revisionの送信抑止をローカルで検証 | Notion HTTPアダプター、実サービスの障害・重複排除検証 |

`tests/test_imports.py` は合成データを使います。実研究の再現性や外部APIの疎通を証明するテストではありません。

## 未達の受け入れ条件

- A01–A06：実行仕様・承認ゲート・worker・キュー・停止は未実装。
- A07、A18：ローカル配送台帳、Notion MCP初回配送、Slack Webhook明示送信を確認。Notion HTTP配送、背景worker、実サービス障害回復は未実装。
- A09、A14、A15：GitHub公開とNotionへの継続自動更新は未実装。初回ページには本人メモの独立領域と最終同期日時を設けた。
- A10–A13：プロセス照合・スリープ後の期限再検査・停止は未実装。
- A17：Dailyとページの重複防止は未実装。
- A19：Agentと本人承認のOSレベルの権限分離は未構築・未検証。無人実験は有効にしない。
- A20：有料処理の経路は未実装。予算管理を実装済みとは扱わない。
- A21：現在の取り込み・配送台帳と成果物について検証済み。実行・承認の台帳は未実装のため、システム全体としては未達。

Notionの保存先と初回送信範囲は確定し、CodexのNotion接続で初回登録済みです。SlackはMy Slack/#researchに確定し、Research AgentのWebhookを設定・接続確認済みです。Notion HTTP自動同期の資格情報、GitHub公開範囲、実運用のバックアップ先は未指定です。
Phase 1の「実際の過去結果がNotionに表示されSlackに通知される」一周は対話中の操作で達成済みです。継続自動同期・背景workerは未実装です。

## 次の実装順序

1. 完了：DCLG既存結果4条件の専用アダプターを実装し、ローカル取り込み・レポート・バックアップ復元まで確認。
2. 完了：配送先ごとのoutbox、外部ID対応、配送不明と再試行の扱いをローカル実装。接続先の指定前に外部送信はしない。
3. Notion初回登録・Slack初回通知・専用Webhook接続は完了。次はNotion継続更新と配送の連携。Slack対話機能は別途スコープ確定後に追加する。
4. Phase 1の一周を実データで確認後、固定仕様と本人承認の保護境界を検証してPhase 2へ進む。

## 検証記録（2026-09-21）

- Python要件を3.14系に固定（実環境3.14.2）。開発依存はruff 0.16.8・ty 0.0.82に固定。
- `uv run ruff format --check src tests`、`uv run ruff check src tests`、`uv run ty check`：すべて成功。
- 上記環境で全29テストと保存済み実データ1件の成果物検証が成功。
- `uv sync --offline`：Python 3.14.2で仮想環境を再作成し、パッケージのビルド・インストール成功。`uv.lock`を更新。
- `.venv/bin/python -m unittest discover -s tests -v`：DCLGアダプターテスト追加後、29件成功。
- 実研究の既存結果1件・4条件を取り込み、重複防止・成果物検証・バックアップ復元を実データでも確認。
- 実研究の計算、Notion/Slackへの投稿、GitHubへの公開、有料API呼び出しは実施していません。

## outbox追加の検証（2026-09-21）

- `outbox enqueue/list/retry/recover/resolve` と `status` の配送先別表示を追加。
- 取り込みで自動送信待ち登録はしない。明示的なenqueueで最新revisionの検証済みスナップショットを保存。
- 配送先・実験・revisionの一意性、同時取得、試行トークン、再試行待機時間、外部ID対応を検証。
- 旧revisionの送信抑止、UNKNOWNによる新しい版の配送停止、照合後の再開を検証。
- バックアップに配送履歴・外部IDを含め、復元時は未完了の配送をUNKNOWNに変更。
- 全46テスト、ruffの整形・lint、tyの型検査が成功。既存の仮想環境の実行ファイルを使用。
- 外部配送アダプター・自動再試行・背景workerは未実装。Notion/Slackの実接続、外部での重複排除、HTTP応答の分類は未検証。
- 次に必要なのは、Notionの対象ページ、Slackの通知先、送信する情報の範囲の指定。その後、接続を実装・検証する。

## Notion保存先の作成（2026-09-21）

大学アカウントのワークスペースにResearch Homeと「実験結果」「タスク」「振り返り」を作成し、ホームの再取得で配置を確認した。
保存先IDと構成は[Notion保存先](notion-destination.md)に記録。上記の「Notionの対象未指定」は解消した。
実研究の結果送信、Research OSのHTTP接続・自動同期はまだ実施していない。送信範囲と認証方式、Slack通知先は引き続き確認が必要。

## Notion初回登録と出力CLI（2026-09-21）

- 本人が指定した範囲で、DCLGの既存結果1件・4条件を大学アカウントのNotionに初回登録。
- 集計値・評価条件・検査結果・定型レポートを送信。元CSV・研究コードは添付していない。
- 作成前に実験IDで重複を照合。読み戻した表の数値、本文全体、出典ハッシュ、イベントID、親data sourceを検証。
- 最終同期日時を記録し、ホームに最近の結果へのリンクを追加。本人メモの領域を保持。
- `notion export` を追加。DCLG専用の送信データを再生成し、配送先別名とdata sourceを固定。CLI自身は通信しない。
- outboxはSUCCEEDED、確認済みページIDと読み戻し記録を保存。contextも配送台帳を参照するよう更新。
- 全53テスト、ruffの整形・lint、tyの型検査が成功。
- 実データのバックアップ・別ディレクトリへの復元で、成果物・配送履歴・外部ID・配送先対応の保持を確認。
- Notion MCPを利用する対話中の配送を確認したもの。新しいrevisionの継続更新・HTTP自動同期・Slack通知・背景workerは未実装。Phase 1全体はまだ未達。

## Slack初回通知（2026-09-21）

- 本人指定のMy Slack / #researchにDCLGの結果概要とNotionリンクを通知。
- 通知先ID、メッセージリンク、確認範囲は[Slack通知先](slack-destination.md)に記録。
- 投稿先・イベントID・Notionリンクを読み戻して確認。表ブロックは読み取りツールに現れず、表の読み戻し照合は未実施。
- Notion・Slack両方の配送をSUCCEEDEDとしてSQLiteに記録し、contextを再生成。
- 対話中の操作で、Phase 1の受け入れシナリオ「過去結果の取り込み → Notionに表示 → Slack通知」を初めて完走。
- 継続運用のHTTP自動同期・新revisionのNotion更新・Daily/Weeklyは未実装。Phase 1の全機能完成や無人稼働の完成を意味しない。

### Slack Webhook transport追加（2026-09-21）

`slack configure`と`slack send`を実装。非表示URL入力、0600保存、送信先固定、リダイレクト禁止、最大1件明示送信、受付応答の台帳保存に対応。
実メッセージIDを返さないWebhook成功は専用受付記録として保存する。曖昧な失敗はUNKNOWNで停止。
専用アプリResearch Agentを作成、My Slack/#researchへのインストール・Webhook発行完了。ユーザーによるローカル秘密ファイル保存後、実Webhook接続試験に成功。#researchの投稿をSlack読取で照合済み（1789993379.003809）。定期送信は未設定。

## 同期の順序制御（2026-09-21）

`sync prepare` / `sync notify`を追加。同一revision・snapshotのNotion保存確認後のみSlack通知を許可し、確認済みNotionページへのリンクを含める。対象event_idに限定したclaimに対応。未確認・UNKNOWN・完了済みの扱いを含め全66テスト、lint、型検査が成功。実DCLG rev1はDONEで再送しないことを確認。Notion配送そのものは接続ツールを利用する設計で、ローカルHTTP実装は未追加。定期タスクは実行タイミングの回答待ちで未作成。詳細は[sync-automation.md](sync-automation.md)。

## 登録直後同期の実装（2026-09-21）

ユーザーは登録直後の同期を選択。Notion HTTPアダプター、認証の非表示入力、同期の有効化・停止、取り込み後フックを追加。新revisionのレポート追記と機械管理プロパティ更新を行い、読み戻し検証後にSlack通知する。途中失敗はUNKNOWN、ローカル取り込みは保持。全75テスト・lint・型検査成功。専用Notion認証は未設定、実HTTP疎通・有効化は未完了。定期タスクは作成しない。

## 登録直後同期の有効化（2026-09-21）

本人が専用Notionトークンを保存後、実験結果data sourceへのHTTPアクセスを検証し、immediate-sync.jsonを作成して有効化した。既存DCLGページの親・実験ID・revision・snapshotを確認し、Last Syncedを同じ値で書き戻して更新権限と読み戻しを検証。新規ページ作成・レポート追記の実サービス試験は未実施（模擬クライアントのテスト済み）。既存rev1のsync runはDONEで、重複保存・Slack再通知なし。実接続の記録はstate/outbound/notion-http-connection-check.jsonに保存。

## 架空データによる実サービス同期検証（2026-09-21）

本人の依頼で、research-os-selftest / SYNTHETIC-SYNC-20260921を独立した検証用stateに登録し、実Notionでrev1作成、検証用本人メモとReview Status設定後にrev2の登録直後同期を実行。レポート本文・数値表・プロパティ読み戻し、本人メモと確認済み状態の保持に成功。同じrev2を再同期してDONE、Slack送信試行は1回のみ。Slackチャンネルを読み戻し、イベントIDとNotionリンクを確認。
検証ページ: https://www.notion.so/3e2f46eb69cd81cdb701ead5194346e3
ページ名は【接続テスト・架空データ】で識別。実研究のDCLG rev1と本番取り込み台帳は変更していない。検証台帳・記録は .research-os/live-sync-check、再現スクリプトは scripts/check_live_sync.py（2026-09-27に削除。旧DBの項目を前提とし動作しなくなったため。git履歴 ac23875 を参照）。全75テスト・lint・型検査成功。

## Phase 2：固定実行仕様の準備（2026-09-21）

experiment register/list/checkを追加。正規化した仕様のハッシュをSQLiteに保存し、commit・依存ロック・入力manifestとファイル・run件数・時間等を検査。同一revisionの内容変更を拒否し、実行前相当の再検査に対応。模擬Gitと入力を使った9件を含む全84テスト、lint・型検査成功。
現時点の到達点は候補仕様の登録・検査。承認発行、OS権限分離、Runner、停止・復帰、実行結果収集は未実装。checkはBLOCKED・executable:falseを返す。A01–A06およびPhase 2全体は未達。詳細は[execution-proposals.md](execution-proposals.md)。

## Phase 2：Runner共通部分（2026-09-21）

固定Git blobと入力の独立コピー、実行試行・イベント台帳、重複投入抑止、条件失敗時の後続停止、期限・停止要求、UNKNOWN、復元時の未完了実行隔離を追加。標準の実行アダプターは起動を拒否し、試験では模擬プロセスを使用。全92テスト・lint・型検査成功。OS権限分離・実プロセスRunner・成果物収集は未完了。専用OSユーザーまたは手動起動の方式をユーザーが検討中。

## 2026-09-22：Cloudflare受付APIのローカル検証

Workers + D1の登録・改訂・取得・開始・heartbeat・完了・取消・UNKNOWN照合APIを追加。認証を受付とMacで分け、開始許可は一度だけ発行する。Miniflare/workerdのローカルD1結合テスト13件成功。[接続契約](cloudflare-intake.md)を追加した。クラウド配置・Mac接続・定期起動は未実施。

## 2026-09-22：Macランナーと受付APIの単発接続

cloud-run / cloud-resolveと永続接続台帳を追加。開始意図を再実行せず、完了報告のみ再送する。Python接続テスト16件、実ローカルWorkers/D1とのHTTP結合を含むNode14件を確認。[Mac接続CLI](mac-cloud-bridge.md)に操作と照合手順を記載。定期取得・launchd・クラウド配置・実機復帰試験は未実施。

## 2026-09-22：定期取得・launchdとメール自動起動の削除

cloud-poll / launchd-writeとlaunchd用入口を追加。Python14件を追加し、全172件中171件成功・実Docker1件スキップ。実Macの一時LaunchAgentから空受付を2回取得し、検証登録を解除した。研究用の本番常駐は未有効化。本人の依頼でcom.pepushi.mail-assistantをbootoutし、対応plistを削除、登録とファイルの不在を確認。[操作・検証記録](nightly-launchd.md)を参照。

## 2026-09-22：Task原本を各研究リポジトリへ分離

本人の希望によりTask本文をresearch/tasks/Task-ID.jsonでGitHub管理する方針へ変更。クラウド受付はschema 2のGit参照のみ受理し、Macが許可commitからTaskを読み込む。task-reference CLIとひな形を追加。Git参照10件を追加し、Python182件中181件成功・1件スキップ、Node15件成功。本人指定のDCLG研究リポジトリへTask手順・コピー用テンプレートを追加し、READMEと既存進捗メモへ入口を追記。既存の未コミット内容は保持した。実行用Taskの登録・クラウド配置は未実施。

## 2026-09-22：Task受付操作CLI

- cloud-register / cloud-revise / cloud-cancel / cloud-showを追加。登録・訂正は許可commit内のTaskと照合し、本文を送らない。
- 受付用認証を分離し、応答不明時は同じ操作・ID・JSONでの照会と再送を案内。取消の受付と実プロセス停止を区別。
- 手順は[intake-cli.md](intake-cli.md)。クラウド配置・実Task登録・本番常駐の有効化は未実施。

## 2026-09-22：Cloudflare初回配置とMac接続

Workers + D1へsynthetic projectのみを許可して配置。実クラウドへCLI登録・訂正、Mac模擬Codex実行、Daily、完了報告まで成功。接続時の403を受け、HTTP User-AgentにResearchOSの識別名を追加。証拠・配置先・残課題は[配置記録](cloudflare-deployment.md)を参照。実研究の運用・本番launchd・Cronは未有効化。

## 2026-09-23：研究範囲の説明を修正

研究計画・進捗メモ・README・Taskfile・原稿構成を再確認。直近のDCLD尺度比較と、RQ1〜RQ3を扱う研究全体を区別し、Taskガイド・テンプレートを修正。既存project IDと取り込み済み記録は保持。[範囲と作業選定](research-scope.md)を参照。研究実験・本番設定の変更はない。

## 2026-09-23：Notionと生成元への範囲修正の反映

Research Home・DCLD個別結果・過去Dailyを更新し読み戻し確認。タスク・振り返りDBと停止中の自動化も点検。Notionタイトル・自動レポート生成元・運用文書・ローカルDaily入力例も修正。過去の数値・出典・同期ID・本人欄と保存済み成果物は保持した。詳細は[点検記録](research-scope.md#反映先の点検2026-09-23)。
