# Research OS

**現在地は[進捗の概要](docs/current-state.md)から確認できます。** 毎日のTaskはSlackの[Daily](docs/slack-daily.md)で相談・登録します。 夜間Taskを管理してMacのCodexで1回実行するCLIを追加し、[実Codexから実Dockerの合成実験・Daily作成まで確認](docs/nightly-docker-live-check.md)しました。[ローカル夜間実行の手順](docs/nightly-local-runner.md)を参照してください。

[設計書](docs/research-os-v2-local-first-design.md)に基づく、Macローカルの研究記録システムです。
Dailyから実験の起動・結果収集・Notion保存・Slack通知までつなぐ機能を追加しました。
Docker内での実行、日次の時間予算、重複抑止、数値検査、Markdown/HTMLレポート、Dailyの作成・配送に対応します。
[自動化の運用手順](docs/autonomy-operations.md)を参照してください。

採用方針は **各研究リポジトリでTaskをGitHub管理し、Cloudflareには参照・時刻・状態を保存、Macで夜間にCodexと実験を動かす** 構成です。[Taskの置き方と参照生成](docs/repository-tasks.md)を参照してください。Codexは既存サブスクを使い、追加クレジットや有料APIへ自動で切り替えません。MacのCodexランナーはローカルCLIとして実装しました。[クラウド受付API](docs/cloudflare-intake.md)は実装・ローカル検証済みです。[Macからの単発API接続](docs/mac-cloud-bridge.md)もローカル検証済みです。[定期取得・launchd設定生成](docs/nightly-launchd.md)も追加し、一時LaunchAgentの起動を実Macで確認しました。クラウド配置・本番常駐有効化・Slack依頼受信は未実施です。[最新の方針](docs/autonomous-workflow.md)と[実装計画](docs/nightly-implementation-plan.md)に実装順序・完了条件を記載しています。

架空データの実験は、実起動からNotion保存・Slack通知まで一周を検証済みです。
本研究の実行範囲とDaily時刻は確認中のため、本運用の自動実験は無効、定期タスクは停止状態です。
研究ごとの出力を主要指標のJSONへ書き出す処理と、依存環境を含むDockerイメージが必要です。

保存済み結果の手動取り込みも引き続き利用できます。2026-09-20のDCLD尺度比較の既存結果1件・4条件は登録・同期済みです。
汎用JSONの手動取り込みはローカル保存に対応し、外部同期はDCLD尺度比較・自動実験記録・Dailyが対象です。
専用OSアカウントの追加は不要です。

対象研究の範囲は[研究範囲とTaskの選び方](docs/research-scope.md)を参照してください。既存のDCLD比較取り込みは研究内の一実験に対応するもので、Task管理の対象を限定しません。

## 起動

Python は 3.14.10 を使います（`.python-version`）。`requires-python` は `>=3.14.10,<3.15` で、セキュリティ修正版の 3.14.10（`ssl` での漏えいCAの不信任・`tarfile` のリンク拒否など）を下限にしています。実行時の依存はPydantic（設定ファイル・ドメインのモデル）とInjector（依存の組み立て）です。バージョンはpyproject.tomlとuv.lockで固定しています。

```bash
uv sync --locked
uv run researchctl doctor
uv run python -m unittest discover -s tests -v
```

`uv sync --locked` は開発用のruff・ty・import-linterもインストールします。バージョンはpyproject.tomlとuv.lockで固定しています。
ビルド時にはsetuptoolsの取得が必要です。

## 開発時の検証

```bash
uv run ruff format --check src tests scripts
uv run ruff check src tests scripts
uv run ty check
uv run lint-imports
uv run python -m unittest discover -s tests -v
(cd cloudflare/intake && npm ci && npm test)
```

整形を適用するときは `uv run ruff format src tests scripts` を使います。
ruffは `src`・`tests`・`scripts`、tyは `src` と `tests` をPython 3.14を対象に検査します。
Workerのテストはリポジトリ直下の `.venv` のPythonを使うため、先に `uv sync --locked` が必要です。
同じ検査はGitHub Actions（`.github/workflows/ci.yml`）でpush・PRごとに実行します。実Codex・実Docker・秘密情報が必要な `scripts/check_live_*` はCIでは実行しません。
設定の参照：[ruff公式](https://docs.astral.sh/ruff/configuration/)、[ty公式](https://docs.astral.sh/ty/reference/configuration/)。

## コードの構成

`src/research_os/` の下を層ごとに分け、各層の中を機能（`nightly`・`daily`・`delivery`・`experiments`）で分けています。

| ディレクトリ | 置くもの |
|---|---|
| `controllers/` | CLI（入口は `cli.py`、サブコマンドは機能ごとに `commands/`）と常駐サービスの起動口（`services/`）。依存の組み立て（`container.py`）もここで行う |
| `usecase/<機能>/` | ユースケース。夜間ジョブの実行、Daily、Notion・Slackへの配送、実験など |
| `domain/models/`・`domain/services/` | 業務のルール。夜間ジョブの状態、Task参照、実験仕様、記録種別、レポートなど |
| `infrastructures/` | SQLite（DBファイル単位のバックアップ・復元を含む）・Cloudflare・Codex・Docker・Git・Slack・Notion・launchd・設定ファイルの実装 |
| `research/<研究>/` | 研究固有の処理（下記） |

依存してよい向きは controllers → usecase・infrastructures → domain・research です（domain と research は互いに参照してよい）。ユースケースは、domain に定義したインターフェース（`IUnitOfWorkFactory`・`IClock`・読み取り用リポジトリなど）をコンストラクタで受け取ります。インターフェースに実装を結び付けるのは `controllers/container.py`（Injector）だけです。usecase と infrastructures は互いに import しません。[import-linter](https://import-linter.readthedocs.io/)（`uv run lint-imports`）が `pyproject.toml` の `[tool.importlinter]` に従って検査します。既知の違反として除外しているものはありません。import はすべて `research_os.` から始まる絶対参照で、ファイルの先頭に書きます（ruff の `TID252`・`PLC0415` で検査）。テストが差し替える関数は `from パッケージ import モジュール` で取り込み、`モジュール.関数()` と呼びます。関数の中でクラスを定義しません（テストの偽物もモジュールの先頭に置き、必要な値はコンストラクタで受け取る）。`# noqa`・`# type: ignore` で検査を外すのは、外す理由をコメントに書ける1〜2か所に限ります。`src/`・`tests/` のファイルの先頭には docstring を書きません。コードから読み取れない決まり（「自動では再送しない」など）は、そのクラス・関数の docstring に書きます。`scripts/` の docstring は `--help` に出すため残します。docstring とコメントは日本語で書きます。

## 研究固有の処理を追加するとき

共通モジュール（レポート・Notion・Slack・CLI）は研究名で分岐しません。
研究固有の取り込み・レポートは `src/research_os/research/<研究>/` に置き、project IDで識別します。
project IDはCloudflareの受付API（`ALLOWED_PROJECTS`）・Macの接続設定（`projects`）・Git内Taskと共通です。
現在は `research/multilingual_embedding_geometry/`（project ID `multilingual-embedding-geometry`）があります。

研究ごとに `STUDY = research.base.Study(...)` を1つ定義し、`research/__init__.py` の `_STUDIES` に加えます。

- `project_id`・`title`：CLIの `researchctl study <project_id> ...` とヘルプに使います。
- `kinds`：`summary.kind` の値と記録種別（`domain/models/kinds.py` の `RecordKind` の派生）の対応。レポート本文・研究の現在地・Notion項目・同期対象かどうかを定義します。project ID・記録種別の重複は読み込み時に拒否します。
- `commands`：`research.base.StudyCommand` の並び。`researchctl study <project_id> <コマンド>` で呼び出します。`run(args, ports)` の `ports`（`research.base.StudyPorts`）から Git の読み出しなどの外部接続を使い、infrastructures は直接 import しません。`imports_result=True` の場合、保存・登録直後の同期・終了コードは `import-results` と同じ処理を使います。
- `daily_references`：Slack Dailyの壁打ちでCodexに最初に示す、研究リポジトリ内の資料（相対パス・glob）。省略時は `AGENTS.md`・`README.md`・`research/tasks/` です。

研究の進め方・レポートの流儀など、研究固有の指示は研究リポジトリの `AGENTS.md` に置きます。夜間のCodexはそれに従います。

正規化した取り込み形式（`import-results`）で表せる結果は、研究固有のコードを追加せずに取り込めます。
テーブル定義は `infrastructures/sqlite/schema.py`、Git操作は `infrastructures/git/vcs.py` の `git`（本人の認証情報を使う操作は `user_git`）、設定ファイルの型とparseは `infrastructures/config/settings.py`（Pydantic。strict・不変・未知項目の拒否・エラーに入力値を出さない）、研究リポジトリへのTaskのpush・PR作成は `infrastructures/git/research_repo.py`、認証情報ファイルの読み込みは `infrastructures/config/credentials.py` の `read_secret`、LaunchAgentの生成は `infrastructures/launchd/launchd.py`、外部HTTPのリダイレクト禁止は `infrastructures/net.py` の `opener` に集約しています。

## 合成データでの確認

以下の例は研究結果ではありません。例示用の数値2と4を取り込みます。
テスト用の状態ディレクトリを指定してください。既定の保存先はGit管理外の `~/.local/share/research-os` です。

```bash
uv run researchctl --state-dir /tmp/research-os-demo import-results examples/historical/import.json
uv run researchctl --state-dir /tmp/research-os-demo status
uv run researchctl --state-dir /tmp/research-os-demo verify
uv run researchctl --state-dir /tmp/research-os-demo context build
```

`import-results` はレポートの保存先を表示します。同じID・revision・内容の再取り込みは既存記録を返します。
内容が変わった場合はrevisionを増やしてください。元の出典・検査結果を上書きしません。
検査不適合でも証拠を保存し、終了コード2を返します。入力形式の誤りなど処理できない場合は終了コード1です。

現在の取り込み形式は[例](examples/historical/import.json)を参照してください。設計書の実行仕様YAMLとは別の形式です。
実研究の入出力を確認するまでは、この形式への変換アダプターは確定しません。

- `runs` は予定した全条件を列挙します。欠測の条件も残してください。
- 各指標ファイルはmanifestと同じディレクトリ配下の相対パスで指定します。
- 指標名・単位・評価器・比較グループが全runで一致し、全数値が有限の場合だけ平均を出します。
- 比較グループは取り込み元が指定する値です。実際の条件の同等性を自動判定した証拠にはなりません。
- 集計方法は `mean` と `none`（条件別・集計なし）に対応します。他の方法を黙って平均に置き換えません。
- 取り込みは過去の結果の記録です。承認済み実行や実験成功として扱いません。
- ローカル保存はバックアップや権限分離の保証ではありません。

取り込んだ出典・summary・reportは生成時のハッシュと照合できます。`context build` も照合後に生成します。
生成ファイルを本人メモとして直接編集せず、考察は別の文書に残してください。

次に必要な情報と受け入れ条件の状況は[実装状況](docs/implementation-status.md)に記録しています。

## 多言語埋め込み研究の結果を探す

`uv run researchctl study multilingual-embedding-geometry discover '<研究リポジトリのパス>'` で、実験メモとmanifestに記録された出力を探索します。
研究コードやモデルを実行せず、状態DBを作らずに候補をJSONで表示します。
出力の存在とCSVの行数照合は行いますが、研究上の数値の正しさや実験成功を判定するものではありません。
指定された研究の確認結果は[研究リポジトリの調査記録](docs/dclg-discovery.md)にあります。

## DCLD尺度比較の保存済み結果を取り込む

```bash
uv run researchctl --state-dir .research-os/state \
  study multilingual-embedding-geometry import-dcld-unit-comparison \
  '/Users/yuhei/Desktop/Research/Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings'
uv run researchctl --state-dir .research-os/state verify
uv run researchctl --state-dir .research-os/state context build
```

このアダプターは2026-09-20のDCLD尺度比較形式専用です。LaBSE/XLM-R × none/unitを1件の過去実験・4条件として保存します。
4条件をまとめた平均値は作らず、1言語除外の中央値とBY補正件数、66ペアの平均相関と共有分野順列検定のp値を分けて表示します。

auditの出典ハッシュ、CSVの行数・言語と分野の組、モデル・正規化・split・検定条件、比較表と元の集計値を照合します。
不一致・欠測があれば取り込みを停止し、部分的な成功として登録しません。評価コードは読み取るだけで実行しません。
現行コードが実験時のハッシュと異なる場合、この実験の調査で特定したcommit `156c0b4` の同じファイルを読み、ハッシュ一致を必須とします。
取得したコードと実測結果の出典は成果物内に保存します。現行HEADや過去commitを、実験時の全体の実行commitと推測することはありません。

研究リポジトリは変更しません。今回の保存先 `.research-os/state` はGit管理外です。
既定の保存先とは異なるため、状態確認・context・バックアップにも同じ `--state-dir` を指定してください。
同じ結果は重複登録されず、変更された出典を取り込む場合は新しい `--revision` が必要です。

この記録のproject IDは、研究のproject IDを改名する前に取り込んだ `dclg`（実験ID `DCLG-2026-09-20-UNIT-COMPARISON`）のままです。
IDはハッシュ固定の証拠とNotion・Slackの同期済み記録に含まれるため変更しません。`src/dclg` は研究コードのPythonパッケージ名です。

## バックアップと復元

```bash
uv run researchctl --state-dir /tmp/research-os-demo backup /tmp/research-os-demo-backup
uv run researchctl --state-dir /tmp/research-os-restored restore /tmp/research-os-demo-backup
uv run researchctl --state-dir /tmp/research-os-restored verify
```

バックアップ先と復元先は、まだ存在しないディレクトリを指定します。
SQLiteのbackup APIで一貫した台帳を取得し、対応する出典とレポートをハッシュ付きで保存します。
復元時はハッシュとDBの整合性を検査し、成果物の参照先を復元先に合わせます。
contextは再生成できます。現在の対象は取り込み記録と配送台帳で、将来の実行中プロセスを復元する機能ではありません。
同じ端末内のバックアップでは端末故障に備えられないため、実運用の保存先は別途決定します。

## ローカルの送信管理（outbox）

取り込みと送信待ち登録は別の操作です。登録だけでは通信しません。
配送先は `notion:research-home` や `slack:research-updates` のような固定の別名で指定します。
`notion export` は配送先の別名とdata source IDを台帳に固定します。HTTP配送は設定済みの登録直後同期または `sync run` が担当します。
URLやトークンを別名に含めず、接続実装時に対象ページ・チャンネルと送信範囲を確認します。

```bash
uv run researchctl --state-dir /tmp/research-os-demo outbox enqueue \
  synthetic-demo DEMO-001 --destination notion:research-home
uv run researchctl --state-dir /tmp/research-os-demo outbox enqueue \
  synthetic-demo DEMO-001 --destination slack:research-updates
uv run researchctl --state-dir /tmp/research-os-demo outbox list
uv run researchctl --state-dir /tmp/research-os-demo status
```

指定実験の最新revisionの成果物を検証し、数値・評価条件・取り込みIDを含むスナップショットを保存します。
元の出典ファイルは添付せず、汎用形式の元ファイル絶対パスも除きます。研究上の問いや条件名などの本文は残るため、
この内容全体を外部送信してよいという承認にはなりません。同じ配送先・実験・revisionを再登録しても増殖しません。
`outbox list` は内容、試行履歴、イベントごとの確認済み外部IDと、配送先で最後に確認した外部IDを表示します。
`status` の `external_sync` は配送先ごとの一覧です。空の一覧は未登録です。

| 状態 | 意味 |
|---|---|
| `PENDING` | 送信待ち |
| `IN_FLIGHT` | 配送処理が取得済み |
| `SUCCEEDED` | 外部IDを伴う成功記録あり |
| `FAILED` | 未配送が確認された失敗。明示的な再試行が可能 |
| `UNKNOWN` | 応答不明・期限切れ・復元後など。照合が必要 |
| `SUPERSEDED` | 新しいrevisionがあるため、古い送信待ちを抑止 |

`outbox retry <event_id>` は `FAILED` だけを送信待ちに戻します。待機期限は短縮しません。
`outbox recover` は期限を過ぎた `IN_FLIGHT` を `UNKNOWN` に変更します。
`UNKNOWN` は同じ配送先・実験の新しい版の配送も止めます。旧送信処理が停止したことと外部の配送結果を確認してから、
`outbox resolve <event_id> --outcome SUCCEEDED --external-id <確認済みID> --note '<停止確認と照合根拠>'`
で記録します。未配送を確認した場合は `--outcome FAILED` とし、その後で必要なら `retry` します。
確認メモには認証情報を入れないでください。タイムアウトだけを根拠に未配送と断定しないでください。

配送アダプター向けのPython APIは `Outbox.claim` / `finish` です。SQLiteの排他トランザクションと試行トークンで
同じイベントの同時取得と古い試行からの完了記録を防ぎます。未配送が確定しないエラーは `UNKNOWN` とし、
レート制限等の待機時間は `retry_after` に秒数で渡します。自動再試行・背景workerはありません。HTTP配送は明示操作または登録直後同期で行います。
Notionは同一実験の既存ページIDを維持し、SlackはrevisionごとのメッセージIDを保存する想定です。
配送先の別名を後から別のページ・チャンネルに転用しないでください。外部での重複排除自体は未検証です。

バックアップはoutbox、配送履歴、外部ID対応も含みます。復元後は、バックアップ取得後に送信された可能性を考慮し、
`PENDING`・`FAILED`・`IN_FLIGHT` を `UNKNOWN` に戻します。復元元の送信処理を停止してから照合してください。

## Notionへの初回登録と送信データの再生成

当初は大学アカウントの[Research Home](https://app.notion.com/p/3e2f46eb69cd817ebbefdd6d7f7d0d64)に、
[DCLD尺度比較の既存結果1件・4条件](https://app.notion.com/p/3e2f46eb69cd81b589a1d75fc7da2c0b)を登録済みです。
数値・評価条件・検査結果・定型レポートを送信し、元CSV・研究コードは添付していません。
Notionから読み戻した本文・プロパティを照合し、ページIDと照合記録をoutboxに保存しました。

2026-09-27に保存先を個人ワークスペースの「Research Knowledge」DBへ切り替えました。
プロパティはTitle・Explanation・Research・日付だけで、照合用の値は本文に書きます。現在の値と切替記録は[Notionの保存先](docs/notion-destination.md)を参照してください。

```bash
uv run researchctl --state-dir .research-os/state notion export \
  dclg DCLG-2026-09-20-UNIT-COMPARISON \
  --destination notion:research-knowledge \
  --data-source-id 1e703e58-e494-80ff-911e-000b2b90ad56 \
  --research-page-id 3e803e58-e494-8070-b1b3-f38f79a8b0ed
```

このコマンドは対応する記録形式（DCLD尺度比較・自動実験・Daily）を対象にします。検証済みの最新revisionをoutboxに登録し、Notion MCP向けのページ作成データをJSONで返します。
送信・配送試行の取得はしません。成功済みのイベントは `SUCCEEDED` と既存ページIDを返します。
返された `request` を無条件に再送しないでください。新しい版の更新はHTTP同期処理が担当します。

対話中の配送手順は、大学アカウントとdata sourceの確認、実験IDでの既存ページ照合、outboxのclaim、
Notion作成、読み戻し検証、最終同期時刻の記録、outboxのfinishです。
応答不明はUNKNOWNとし、外部で照合するまで再送しません。本人のReview Status・メモを更新対象に含める再利用はしないでください。
今の出力は初回作成用で、既存ページへの全文置換やプロパティ上書きに使うものではありません。

Notionの日時プロパティは今回の読み戻しで分精度になりました。元の取り込み日時は本文に保持しています。
モデル・正規化条件をまとめたMetric Valueと、未確認の実験完了件数・開始終了日時は空欄です。
contextにも配送台帳の状態と外部IDを表示しますが、生成時にNotionの現況を取得する機能ではありません。

outbound内の送信プレビューは再生成可能な作業ファイルで、バックアップ対象に含めません。
今回の読み戻し記録は配送履歴にも保存しており、SQLiteのバックアップに含まれます。
初回登録にはNotion MCPを使用しました。現在はResearch OS単体の認証・HTTP同期も設定済みです。背景workerはありません。

## Slackへの初回通知

本人指定のMy Slack / #researchへ、[DCLD尺度比較の結果概要とNotionリンクを通知済み](https://myslack-0fo8027.slack.com/archives/C0C34HYK7UK/p1789990606624319)です。
通知先は[Slack通知先](docs/slack-destination.md)に記録しました。
対話中の操作で、過去結果の取り込み・Notion登録・Slack通知の一周を確認しました。
配送台帳は両方SUCCEEDEDです。現在は登録直後のHTTP同期も設定済みです。

Slackの専用Webhookによる明示送信に対応しました。設定方法・現在の接続状態・配送結果の扱いは[Slack設定](docs/slack-destination.md)を参照してください。定期送信は未実装です。

対応形式の結果の登録直後にNotion保存・Slack通知を続ける機能を追加しました。専用Notion認証の設定後、`sync enable-immediate`で有効化します。[設定と失敗時の再開手順](docs/sync-automation.md)を参照してください。

承認型実行の準備として、固定仕様の登録・検査コマンドを追加しました。[実行候補の登録手順](docs/execution-proposals.md)を参照してください。候補の保存と変更検出に対応しています。実験起動は別経路の`autonomy run`が担当し、設定済みの研究範囲と予算を検査します。

Task参照の登録・訂正・取消・照会は[受付操作CLI](docs/intake-cli.md)を参照してください。
