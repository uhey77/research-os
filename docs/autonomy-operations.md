# 自動実験とDailyの運用

## 運用方針の更新（2026-09-22）

Cloudflareで受付・定期ジョブ登録を行い、Macが取得してサブスク認証のCodex CLIとDocker実験を夜間に動かす方針を採用した。朝はDailyを確認し、次の夜へ指示を引き継ぐ。[最新方針](autonomous-workflow.md)と[実装計画](nightly-implementation-plan.md)を参照。Macランナーは[ローカルCLI](nightly-local-runner.md)として実装済み。受付API・Mac接続・定期取得・launchd設定生成は実装・ローカル検証済み。クラウド配置・本番常駐の有効化は未実施。詳しくは[現在地](current-state.md)を参照。以下は既存の実験CLIの運用手順である。

既存のCodex定期タスクはPAUSEDのまま。新構成の有効化時はCloudflareを唯一の定期ジョブ登録元とし、旧タスクを並行稼働させない。正確な時刻と本研究の予算は有効化前に確定する。

## 実装した経路

`autonomy run` が固定仕様を検査し、1日の時間予算を予約してDocker内で条件を順に実行する。終了後は結果の収集・数値検査・Markdown/HTML作成・Notion保存・読み戻し検証・Slack通知を続ける。本人による結果フォルダの登録操作は不要。

従来案ではDailyの判断・実験案の作成をCodexの定期タスクが担当する想定だった。新構成ではMacランナーが起動するCodex CLIが担当し、CLIは実行・保存・配送を担当する。CLI自体がLLMを呼んで新しい研究仮説を生成するわけではない。本人が指定した研究範囲・実行時間・時刻を設定してから定期タスクを有効にする。

## 現在の状態（2026-09-22）

- 架空データの実プロセスで、起動・通信遮断・コード/入力の書込拒否・収集を検証した。
- 同じ架空結果を実Notionへ保存し、Slack research通知まで成功した。本研究の実験結果ではない。
- 時間切れ後に、別プロセスグループの子プロセスも停止することを実Dockerで確認した。
- 定期タスク `research-daily` は作成済みだが **PAUSED**。毎日9時は仮設定であり、本人の希望時刻は未確定。
- 本運用の `.research-os/state/autonomy.json` は未作成。DCLGの実験はまだ自動実行していない。
- 検証用設定・成果物は `.research-os/autonomy-selftest-v2/` に分離。初回のDockerログ設定エラーの記録は `.research-os/autonomy-selftest/` に保持する。

## 実行環境

Docker Desktopを起動して使う。実験はネットワークなし、読み取り専用のルート、追加capabilityなしで動く。ホストの環境変数・ホーム・Dockerソケット・Notion/Slack認証は渡さない。必要なコードと入力を読み取り専用マウントし、出力と小さな一時領域だけを書込可能にする。

CPU・メモリ・プロセス数・1ファイルのサイズを制限する。出力全体のディスク容量上限は未実装なので、巨大な出力を生成する実験にはまだ使わない。Dockerの管理者・Codex自身からホストの設定を保護する仕組みではない。今回の権限境界は実験コードに対するもの。

公式仕様：[Dockerの実行制限](https://docs.docker.com/engine/containers/run/)、[network none](https://docs.docker.com/engine/network/drivers/none/)。

研究用イメージは、研究リポジトリの固定済みuv.lockから、依存ファイルのみを独立したビルド領域へ書き出して構築する。ビルドには通信が必要だが、実験には通信を許可しない。`examples/autonomy/Dockerfile`はPython 3.13の公式イメージをdigest固定で使い、requirementsのハッシュを検査する。研究リポジトリ全体をビルドコンテキストとして送らない。

`autonomy configure`には、タグではなく `docker image inspect --format '{{.Id}}' IMAGE` で確認した完全な `sha256:...` を指定する。実行時の自動pullはしない。依存ロックと実行イメージが対応するように構築し、イメージIDを実行記録へ保存する。

## 有効化する設定

```sh
.venv/bin/researchctl --state-dir .research-os/state autonomy configure \
  --repository '/absolute/research/repository' \
  --project-id multilingual-embedding-geometry \
  --image 'sha256:LOCAL_IMAGE_ID' \
  --daily-seconds 3600 --cpus 2 --memory 2g
```

上は書式例。パス・image ID・時間予算を確定値に置き換える。設定は同じOSユーザーから編集できるため、本人承認の改ざん防止を保証する台帳とは扱わない。復元後に自動的に有効になることを防ぐため、認証情報・同期設定・autonomy.jsonはバックアップ対象外。

時間はJSTの日付ごとに、実際の消費時間ではなく実験の上限時間を丸ごと予約する。失敗や中断でも返却しない。日付をまたぐ実験は起動日の予約に計上する。未完了予約があれば、日が変わっても次の実験は始めない。

## 実験仕様と結果の受け渡し

[実行仕様v2](execution-proposals.md)を使用する。`autonomy run SPEC.json`は登録CLIを経由せず、同じ検査をした固定仕様を保存して実行する。

- repositoryとproject_idは設定と一致させる。
- コードは完全なcommit SHA、依存ロックと入力manifestはSHA-256で指定する。
- 入力は許可した研究リポジトリ内のファイルに限定する。コンテナへはmanifestの順に `/inputs/000000` などへコピーする。
- 対応表は `/inputs.json`、現在の条件・seedは `/run.json`。環境変数 `RESEARCH_INPUTS`、`RESEARCH_RUN`、`RESEARCH_OUTPUT` も使える。
- コードの作業場所は `/code`、Pythonのsrc参照は `/code/src`。`entrypoint.argv`はシェル文字列ではなく引数配列。
- 各条件は `/output/metrics.json` に `{"value": 有限の数値}` を保存する。このvalueは仕様で定義した主要指標。生のCSVを直接この形とみなさず、研究コード側に指標を書き出す小さな処理を用意する。
- `evaluation.aggregation`は `mean` または `none`。異なるモデル・条件を平均すべきでない場合は `none` にする。区間・検定などを勝手に平均へ置き換えない。
- 出力先は `STATE_DIR/results/PROJECT/EXPERIMENT/rev-N`。そこにレポートと成果物の場所を保存する。実験の全出力は `STATE_DIR/execution/ATTEMPT/output/` にある。
- 実行時間上限は停止猶予込みで10秒以上。コンテナ内にもタイマーを置くため、ホスト側のControllerが中断しても実験は無制限に続かない。

主要指標・固定仕様・実行receipt・コンテナ出力・実行ログと生成レポートは、不変の成果物としてハッシュ検査とバックアップの対象になる。自動収集する出力は合計256MiB・2000ファイル以下の通常ファイルに限定し、超過時は収集待ちで止める。ステージングしたコードと入力の作業領域全体はバックアップ対象ではない。

## 状態・停止・再開

```sh
.venv/bin/researchctl --state-dir .research-os/state autonomy status
.venv/bin/researchctl --state-dir .research-os/state autonomy disable
```

`disable`で新規起動を止める。生きているControllerは設定の削除を検出して稼働中コンテナも停止する。Controller自体が停止している場合は、コンテナ内のタイマーによる停止を待つか、実行領域の `RUN.container.json` に記録された名前を照合して `docker kill NAME` で止める。

- `COLLECTING`：コマンド終了済み。出力不足などを確認して `autonomy collect ATTEMPT_ID` で収集・同期を再開する。実験は再実行しない。
- `UNKNOWN`：旧Controllerが止まっていることを確認して `autonomy reconcile ATTEMPT_ID` でコンテナを照合する。稼働中や削除済みで確認できないコンテナは再投入しない。
- `COMPLETED`：出力検査まで成功。配送が別途未完了なら `sync run PROJECT EXPERIMENT` で再開する。
- `FAILED/CANCELLED`：自動再実行しない。Dailyの記録・通知経路で状況を報告する。

同じ仕様ハッシュの再投入は禁止する。訂正時にも、旧実行の停止と出力を確認してから新しい仕様を作る。新しいIDだけを発行して未完了実行を回避しない。

## Daily

```sh
.venv/bin/researchctl --state-dir .research-os/state daily
.venv/bin/researchctl --state-dir .research-os/state daily --brief /absolute/daily-brief.json --publish
```

briefは `findings`（解釈）、`next_actions`（次の作業）、`limitations`（限界）の文字列配列を持つJSON。各配列1〜10件、各2000文字以内。同日の同内容は既存記録を使い、変更時はrevisionを増やす。台帳の観測事実とAgentの解釈を分け、Notionの本人メモは更新しない。

`--publish`がなければローカル保存だけ。定期タスクからは、研究計画とログを読んでbriefを作り、publishまで呼び出す。定期タスクの有効化だけで本研究の実行設定が自動生成されることはない。

## 検証記録（2026-09-22）

- 通常テスト105件中104件成功、実Docker専用の1件は通常実行時にskip。別途Dockerを有効にして、その時間切れ・子プロセス停止テストも成功。
- ruffのlint・format確認、ty、git diff --check成功。
- 架空実験の結果を実Notionへ保存し、Slack通知の配送台帳SUCCEEDEDを確認。結果は[接続確認ページ](https://www.notion.so/3e2f46eb69cd81dda923e5eefa93b1ee)。
- 初回[Daily](https://www.notion.so/3e3f46eb69cd8129a160fb94e48dd693)をNotionへ保存し、Slack通知も成功。
- 最終の収集処理は `.research-os/autonomy-selftest-v3/` の独立した架空実験でも確認。追加の外部通知なし。
- DCLG依存イメージ `research-os-dclg:local` を構築。image ID・元uv.lockのハッシュ・主要ライブラリの版は `.research-os/docker-build/receipt.json` に保存。

本運用の実験は未実施、実行設定は無効、定期タスクは停止中。実行範囲とDaily時刻の回答を待って有効化する。MacとDockerが起動している環境で動かす構成であり、Mac停止中の実行は保証しない。
