# Research OSの現在地

**2026-09-24：Slack上のDailyを追加**。朝08:00に昨夜の結果を#researchへ投稿し、そのスレッドで本人とCodex（読み取り専用）が壁打ちして今日のTaskを決め、「登録」で研究リポジトリのmainへcommit・pushして今夜の枠に登録する（[手順](slack-daily.md)）。夜間の定期取得は、Dailyの「登録」で入れたTaskだけを実行し、登録がない夜・CLIなど別経路で登録されたTaskでは動かない。Slackアプリの権限・Socket Modeは設定済み。トークン保存・常駐有効化・夜間の即時投稿停止は本人の操作待ち。

更新：2026-09-23。**実研究の夜間運用を開始**：Cloudflareで研究project `multilingual-embedding-geometry`（旧ID `dclg`から改名）を許可、本番launchdを常駐、実験予算を設定し、最初のTask task-001を2026-09-24 01:00〜06:00へ登録した。完了後のDailyはNotion保存・Slack通知まで自動公開する。朝に本人が次のTaskを`nightly enqueue`で登録する運用（[手順](intake-cli.md#朝の登録nightly-enqueue)）。研究範囲を再確認し、DCLDの個別検証と研究全体を区別した（[対象研究の範囲](research-scope.md)）。Cloudflareへ受付APIを初回配置し、検証用TaskでMacとの接続・完了報告を確認。Taskの受付登録・訂正・取消・照会CLIを追加。Task原本を各研究リポジトリでGitHub管理し、CloudflareにはGit参照だけを保存する構成へ変更。定期取得・launchd設定生成と実Macでの空受付の定期取得検証を追加。第1段階の実装に加え、本人の依頼で実Codexから実Dockerへの合成実験・結果収集・ローカルDailyまでの単発実行を確認した。

**2026-09-23から実研究（`multilingual-embedding-geometry`）の夜間運用を開始した。一晩の実運転結果は未確認。Slackでの依頼受信、Mac不通時の通知は未実装。**

Dockerまでの確認結果は[接続検証記録](nightly-docker-live-check.md)、実Codex単体の確認結果は[実機検証記録](nightly-live-check.md)、実装の詳細な履歴は[実装履歴](implementation-status.md)、これからの順序は[夜間実行の計画](nightly-implementation-plan.md)、今回の操作は[夜間ジョブの手順](nightly-local-runner.md)を参照してください。

## 全体のどこまで進んだか

```mermaid
flowchart LR
    A[研究リポジトリのTask・commit] --> L
    L --> B[夜間ジョブ台帳・排他取得]
    B --> C[MacのCodex・研究リポジトリの夜間用ブランチ]
    C --> D[差分・検証報告・実験候補]
    D --> E[設定と明示指定がある場合：Docker実験]
    E --> F[結果収集・数値検査]
    F --> G[Notion保存・Slack通知]
    D --> H[Daily作成・任意で公開]
    I[Cloudflare受付API：配置・接続確認済み] --> L[Mac接続CLI：クラウド接続確認済み]
    K[朝の登録：nightly enqueue] --> I
    J[未実装：Slack依頼・訂正受信] -.-> I
```

実装済みの矢印も、全体を実Codex・本研究で一晩運用した証拠ではありません。下表で検証範囲を分けています。

| 機能 | コードの現在地 | 検証・運用の現在地 |
|---|---|---|
| 過去結果の取り込み | 汎用JSON、2026-09-20のDCLD比較専用形式、出典ハッシュ、数値検査、レポート | 過去のDCLD尺度比較の実データ1件・4条件を登録済み |
| Notion / Slack配送 | outbox、読み戻し、登録直後同期、UNKNOWNの照合 | 既存記録では実サービスで架空結果の新規作成・更新を確認。今回は新しい外部投稿なし |
| 固定仕様と実験 | commit・依存ロック・入力検査、Docker隔離、日次時間予算 | 既存記録では架空データの実Docker実験を確認。本研究の自動実験は未実施 |
| 自動収集 | 指標・ログ・出力回収、レポートと配送 | 既存の架空実験で一周を確認 |
| Daily | 台帳の観測事実とbriefを保存、任意で公開 | ローカルの冪等性・実験完了の反映を検証。実験後の結果と実験前メモを分離済み。実験後のAI考察は未実施 |
| 夜間ジョブ管理 | 新規：Task revision、JST予定日、期限、取消、排他取得、試行トークン | 合成Taskで二重取得・古い試行・復元時の再実行防止を検証 |
| MacのCodexランナー | 新規：ChatGPT認証確認、研究リポジトリの夜間用ブランチ（2026-09-27にcloneから変更）、JSONL・差分・最終出力、停止 | 実Codexの合成README編集・検証・差分保存・Daily作成を確認。本研究での作業は未検証 |
| 夜間と実験の接続 | 新規：仕様ハッシュ・attempt対応、既存設定の確認、取消・期限の引継ぎ | 実Codex→実Dockerの合成実験1件を確認。結果3.0、VALID、COMPLETED。長時間の夜間連続運転は未検証 |
| Weekly | 夜間ジョブの属性としてCodexへ振り返りを指示 | 週次の自動登録・実運用評価は未実装・未実施 |
| Taskの受付操作CLI | cloud-register / cloud-revise / cloud-cancel / cloud-show | Git照合・再送・取消状態をPythonとローカルHTTPで検証。本番のTask登録は未実施 |
| Cloudflare受付 | Workers + D1の認証・登録・改訂・排他取得・開始・取消・完了受領 | ローカルAPI・HTTP結合テスト16件成功。本文を含む受付JSONは拒否。検証用projectのみクラウド配置・接続済み。無料枠実測・Cronは未実施 |
| MacとCloudflareの単発接続 | cloud-run / cloud-resolve、永続台帳、heartbeat・停止・完了再送 | 模擬CodexとクラウドAPIで完了報告まで確認。接続処理16件のPythonテスト成功 |
| Mac定期取得・launchd | cloud-poll、launchd-write、秘密値ファイル、停止シグナル対応 | 実Macの一時LaunchAgentで空受付を2回取得。本番常駐は未有効化。スリープ・再起動実機検証は未実施 |
| Slackからの依頼・訂正 | 未実装。既存Webhookは送信専用 | 受信権限・署名検証・Task反映が今後必要 |

## 今回増えたもの

- [Cloudflare配置と接続検証記録](cloudflare-deployment.md)。synthetic projectだけを許可し、登録・訂正・模擬実行・Daily・完了報告を確認。

- [受付操作CLI](intake-cli.md)。固定commitのTask照合後に登録・訂正し、状態照会・取消にも対応。受付用トークンとMac実行用トークンを分離。

- [研究リポジトリごとのTask管理](repository-tasks.md)。Gitから本文を読み、CloudflareにはID・パス・commit・予定・状態だけを渡す。Task参照の生成CLIとひな形を追加。本人指定の多言語埋め込み研究リポジトリに管理フォルダを導入済み。TaskはRQ1〜RQ3・実装・論文を含む研究全体を対象にする。

- [定期取得とlaunchd](nightly-launchd.md)。当日最大1件の取得、設定生成、実Macでの起動検証。本人の依頼でメール用launchdも登録解除・plist削除済み。

- [Macと受付APIの接続CLI](mac-cloud-bridge.md)。開始前の永続記録、通信断停止、実行せず完了報告だけ再送、手動照合の保留解除。

- [Cloudflare受付APIと接続契約](cloudflare-intake.md)。応答再送・同時開始・lease切れ・状態保存後の再起動をローカルで確認。Macとの単発HTTP接続もローカルで確認済み。

- 夜間Dailyの実験前メモと実験後の結果の分離。`nightly report --refresh`による旧版を保持した再生成。

- `nightly register/list/show/revise/run/cancel/recover/resolve/report`。
- 研究リポジトリの夜間用ブランチで作業し、既存データ・`.venv`をそのまま使う。trackedの未commit変更があれば起動しない。元のuntrackedファイルは残し、終了時に夜間の変更だけをcommitして元のブランチへ戻す。固定commit以外の編集は実験コードへ混ぜず、差分をレビューに残す。
- 認証不明・利用枠不足は保留。APIキー環境変数を除外し、有料APIへの切替・自動再試行を設けない。
- Codexが終わっても、要求された実験の状態を確認するまで夜間ジョブを報告待ちにしない。
- 夜間台帳とログ・差分のバックアップ。復元後の未完了ジョブはUNKNOWNにする。

入口となるコードは`infrastructures/sqlite/nightly_jobs.py`・`usecase/nightly/codex_runner.py`、検証は`test_nightly.py`です。CLIと既存autonomy・Daily・backupへ接続しています。

## まだ有効にしていないもの

クラウド受付の配置・認証は検証用projectに対して設定済み。従来の運用記録では`research-daily`定期タスクはPAUSED、本研究のautonomy設定は無効です。**実研究用の本番定期タスク・本運用設定は変更していません。本人の依頼でメール用LaunchAgentは削除しました。** この記述は過去の運用記録に基づき、今回外部サービスの設定を再取得したものではありません。

本運用を開始する前に、本人と次を確定します。

- 最初の対象は本人指定の多言語埋め込み研究リポジトリ全体（project ID: `multilingual-embedding-geometry`。2026-09-23に`dclg`から変更）。DCLDは研究内の一指標であり、Taskを限定しない。research/tasks/に手順とコピー用テンプレートを追加済み。具体的な実行Task・予定・予算は未確定。

- 夜間の開始・終了期限、朝の報告時刻、Weekly曜日。
- 実行する研究とTask、入力データの扱い、実験の時間・CPU・メモリ予算。
- Codexアカウントの追加クレジット・自動購入は、今回本人が無効と確認済み。本運用までに設定を変更した場合は再確認する。
- Cloudflareへ保存する情報、Mac不通時の通知経路、バックアップ先。

既存の追加クレジット設定を自動確認する機能はありません。現在のランナーは本人確認のフラグを必要とし、サブスク枠内での完了や追加料金0円を保証しません。

## 次の実装と確認

1. 第1段階の正常経路を実Codex・実Dockerで確認し、Dailyの実験前メモと実験後の結果の分離も完了。[Dailyの表示と再生成](daily-report-phases.md)を参照。実験後のAI考察を新たに生成する工程は今後の拡張。
2. 第2段階：各研究リポジトリのTask原本を使うschema 2の参照契約、ジョブAPI・認証・lease・冪等な完了報告を実装し、ローカル検証済み。クラウド配置と検証用Taskの接続を確認済み。Cron・無料枠実測は残っている。
3. 第3段階：単発接続・定期取得・launchd設定生成を実装済み。一時LaunchAgentの定期取得を実Macで確認。配置済みAPIとの単発接続は確認済み。実研究用の常駐有効化と実機復帰検証が残っている。
4. 第4段階：Slack依頼の受信と訂正・取消、朝の報告へつなぐ。
5. 第5段階：設定を確定して1課題を一晩運用し、続いて1週間の資源・費用・失敗率を評価する。

## 検証記録

- 今回：NodeのAPI・HTTP結合16件成功。Python全195件中194件成功、実Docker専用1件スキップ（受付操作13件・Git参照10件・接続16件・定期取得14件を含む）。実Macの一時LaunchAgentで空受付の2回取得を確認し解除済み。ruff・tyも確認。その後クラウドへ配置し、模擬Codexで接続を確認。実Codex起動・Notion/Slackの外部投稿なし。
- 以下は第1段階での確認記録。

- Python 3.14の通常テスト：142件中141件成功、実Docker専用1件はskip。
- ruffの整形・lint、tyの型検査を実施。
- 模擬Codexの実プロセスで、正常終了・認証拒否・枠不足・取消・期限・不正な出力を確認。
- 実Codexで合成READMEの編集・検証・ローカルDaily作成を確認。初回に見つかった最終JSONの配列制約の不整合を修正し、新しい合成Taskで再確認した。
- 実Codexが用意した固定仕様を実Dockerで実行し、合成値3.0、隔離検査、結果保存、Daily作成、元ファイル保持を確認。新しい接続検証スクリプトの整形・lint・型検査も成功。
- 実研究の実験、Cloudflareへのデプロイ、Notion/Slackの新規投稿は行っていない。

この文書は現時点の機能一覧です。新しい機能を追加したら、実装状況だけでなく「模擬テスト」「実サービス確認」「運用開始」のどこまで確認したかも更新してください。
