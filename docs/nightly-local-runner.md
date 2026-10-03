# 夜間ジョブのローカル実行

2026-09-22追加。[現在地](current-state.md) / [全体計画](nightly-implementation-plan.md)

第1段階のCLI。ジョブを手動登録して、Mac上で1回のCodex作業を監視する。Cloudflare受付への単発接続は[Mac接続CLI](mac-cloud-bridge.md)として追加した。定期取得とlaunchd設定生成は[常駐手順](nightly-launchd.md)を参照。本番常駐とSlack受信はまだ有効にしていない。

## ジョブの準備と実行

[ジョブJSONの例](../examples/nightly/job.json)をコピーし、研究対象・本人のTask・実在するローカルGitリポジトリの完全なcommit SHA・開始日時・期限へ変更する。例の2099年・ゼロのSHA・パスは実行用の値ではなく、01:30/08:00も本運用の確定時刻ではない。

```sh
.venv/bin/researchctl --state-dir .research-os/nightly-demo nightly register /absolute/job.json
.venv/bin/researchctl --state-dir .research-os/nightly-demo nightly list
.venv/bin/researchctl --state-dir .research-os/nightly-demo nightly show JOB_ID

# アカウントの追加クレジット・自動購入が無効であることを本人が確認してから実行
.venv/bin/researchctl --state-dir .research-os/nightly-demo nightly run JOB_ID \
  --subscription-only-confirmed

# ローカルDailyを作成。公開する場合だけ --publish を付ける
.venv/bin/researchctl --state-dir .research-os/nightly-demo nightly report JOB_ID
```

`run`は実Codexの利用枠を使う操作。登録・一覧・参照だけではCodexを起動しない。`--codex`は信頼するCLIの実行ファイル指定であり、ジョブ本文からコマンドを選ばせる機能ではない。

`--subscription-only-confirmed`はアカウント設定の本人確認を記録するフラグ。CLIから追加クレジット残高・自動購入設定を検証する機能ではなく、料金0円を保証しない。ChatGPT認証を確認できなければ起動を保留する。利用枠の残量は取得せず、枠内で完了する保証も表示しない。

ジョブ項目はすべて必須で、未定義の項目は拒否する。`scheduled_date`は`not_before`のJST日付、日時はタイムゾーン付きISO 8601、`deadline`は開始より後。開始日時より前には起動せず、期限後の取得は`HELD`になる。夜をまたぐdeadlineは指定できる。`weekly: true`は同じCodex作業に週次の振り返りを含める指示であり、別ジョブを増やさない。

同じproject・JST予定日・kindは1件。同じ内容の再登録は既存ジョブを返し、異なるIDでの二重登録も拒否する。

## 状態と訂正・取消

| 状態 | 意味と次の操作 |
|---|---|
| `PENDING` | 登録済み・未取得。開始時刻以降に`run`。訂正は`revise` |
| `CLAIMED` | ランナーが排他的に取得。認証と作業領域を準備 |
| `RUNNING` | Codexまたは紐づいた実験の監視中 |
| `REPORT_PENDING` | Codexと要求した実験の処理終了、Daily作成待ち |
| `COMPLETED` | ローカルDaily作成済み。研究仮説の成立や外部配送成功とは別 |
| `HELD` | 認証・利用枠・開始前の期限超過等で保留。自動再試行なし |
| `FAILED` | 明示的な失敗、またはUNKNOWNを本人が照合済み |
| `CANCELLED` | 起動前の取消、またはランナーによる停止・終了確認済み |
| `UNKNOWN` | ランナー中断・出力不正・実験未完了等。照合前の再起動禁止 |

```sh
# PENDINGの同じTaskを、task_revisionを増やしたJSONで訂正
.venv/bin/researchctl --state-dir STATE nightly revise /absolute/revised-job.json
.venv/bin/researchctl --state-dir STATE nightly cancel JOB_ID
.venv/bin/researchctl --state-dir STATE nightly recover

# 旧Codex・子プロセス・Dockerと成果物を確認した本人の照合記録
.venv/bin/researchctl --state-dir STATE nightly resolve JOB_ID \
  --note '旧プロセスとコンテナの停止確認、および成果物照合の具体的な根拠'
```

実行中の訂正は受け付けず、取消して実行済み部分を確認する。取消要求と停止確認は別で、`cancel`直後の`RUNNING`はまだ停止済みではない。通常の子プロセスはプロセスグループ単位で停止する。

heartbeatのleaseは60秒。`recover`は期限切れの取得・実行を`UNKNOWN`に変え、プロセスを殺したり再実行したりしない。PID再利用による誤停止を避けるため、過去のPIDだけでkillする機能はない。旧試行からの更新は拒否する。同じstate内では実行中・報告待ち・不明の夜間ジョブがある間、新しい夜間ジョブを取得しない。

`resolve`は照合結果を記録して`FAILED`へ閉じる機能で、停止の自動証明や再投入機能ではない。同じジョブ・同じ日の枠は再利用しない。必要なら照合後に次の予定日のTaskとして登録する。OS再起動・スリープからの自動復帰は第3段階の課題。

## 作業領域とCodex起動条件

研究リポジトリそのもの（ジョブの`repository`）に夜間用ブランチ`research-os/JOB_ID`を固定commitから作ってcheckoutし、そこでCodexが作業する（2026-09-27変更。以前は`STATE/nightly/.../workspace`へ独立cloneを作っていたが、Git管理外の既存データ・`.venv`等を引き継げなかった）。夜間はこのフォルダをエージェント専用にする前提で、本人は同時に作業しない。

- 起動前に、trackedファイルの未commitの変更がないことを確かめる。あれば起動せず`HELD`にする。同名の夜間用ブランチが既にある場合も`HELD`。
- 元からあるuntrackedファイル（メモ、入れ子のworktree等）は一覧を記録してそのまま残す。`.gitignore`対象のデータ・`.venv`もそのまま使える。
- 固定commitはremote-tracking refにしか無くてもよい。Slack Dailyが`origin/main`へpushし、ローカル`main`が古いままでも起動できる。
- 元のブランチ（またはdetached HEADのcommit）と夜間用ブランチ名を`branch.json`に記録する。
- 終了時（成功・失敗・取消のいずれも）、ランナーが夜間の変更を夜間用ブランチへ本人の`user.name`・`user.email`でcommitし、元のブランチへ戻す。commitに含めるのはtrackedファイルの変更と、夜間に増えたuntrackedファイルだけ。元からあったuntrackedファイルと入れ子のGitリポジトリは含めない。変更がなければ夜間用ブランチを消す。
- 実装レポートHTMLは、元のブランチへ戻す前に記録ディレクトリの`report.html`へ写す。
- commitまたは復帰に失敗した場合は`branch-error.txt`を残し、研究リポジトリは夜間用ブランチのままになる。ランナー自体が強制終了した場合も同じで、本人が確認して戻す。

Codexは引数配列と標準入力で起動する。Task本文をシェル文字列へ埋め込まない。起動設定は次のとおり。

- ChatGPT認証、OpenAI provider、`workspace-write`、承認の自動拡大なし。
- ユーザー設定・execpolicyルールの読み込みを避けるCLIオプションを必須にする。
- APIキー・provider URL・シェル起動フック等の環境変数は引き継がない。
- Codexのサブエージェント機能とログインシェルを無効化する。
- コマンドのネットワークと追加の一時ディレクトリ書込権限を無効化する。
- 研究リポジトリの`.codex`・submodule・リポジトリ外へ向くtracked symlinkは未対応として保留する。

Codex CLI 0.154.0のヘルプと[公式の非対話実行](https://learn.chatgpt.com/docs/non-interactive-mode)、[認証](https://learn.chatgpt.com/docs/auth)、[設定](https://learn.chatgpt.com/docs/config-file/config-reference)を参照した。実行時にも必要なオプションを確認する。CLI更新時は模擬試験に加えて実CLIで再確認する。

専用OSアカウントによるホストからの隔離ではない。認証情報は既存のCodex認証ストアを利用する。Codexにバックグラウンド・別セッションの子プロセスや実験の直接起動を禁止する指示を渡すが、ホスト上の全プロセスを強制追跡する保証はない。監視プロセス自体が停止した場合の自動清掃は未実装。

## 実験ハーネスとの接続

Codexの最終出力は、`findings`・`next_actions`・`limitations`・`tests`・`experiment_specs`のJSON。前3項目はDaily brief、testsはCodexが報告した検証結果、experiment_specsはworkspace内の実行仕様v2 JSONの相対パス配列。ランナーが検証内容を独立に再実施した証明とは扱わない。

既定では実験候補を保存するだけ。`nightly run ... --run-experiments`を明示した場合、設定済みの`autonomy.json`の研究元リポジトリ・project・日次予算を確認して既存Dockerハーネスへ渡す。autonomy設定はこの操作では作成しない。

- 実験のrepositoryは研究リポジトリ（`autonomy.json`の設定と一致するもの）。code_commitは、今夜の実装を使う実験なら目印の`NIGHTLY_HEAD`、既存コードだけで足りる実験なら固定commitにする。それ以外のcommitは拒否する。未commitの編集を実験コードに混ぜない。
- 実験入力は研究リポジトリ配下に置く。Git管理外の既存データもそのまま入力にできる。
- 入力・依存ロックのハッシュ、出力先、イメージ等の既存検査を適用する。
- 実験の時間上限が「夜間期限の30分前」までに収まらなければ開始しない。残りの30分は実験後のまとめに使う。
- 起動前にジョブへ仕様ハッシュを保存し、終了後にattempt ID・状態を記録する。途中中断時も仕様ハッシュで既存実験台帳と照合できる。
- Codex終了後も、ランナーはDockerハーネスを待ち、取消・期限・設定解除を監視する。実験を切り離してジョブだけ成功にしない。
- `COLLECTING`などの未完了実験が残ればジョブを`UNKNOWN`で止める。収集再開は既存`autonomy collect`を使い、実験を再実行しない。

### 実装から実験・まとめまでの一晩の流れ（2026-10-03変更）

以前は夜間の変更をジョブの最後にまとめてcommitしていたため、その夜に書いたコードはその夜の実験に使えなかった。実験後に結果を読む工程もなく、実データの実験は昼に手動で行っていた。現在は次の順で進める。

1. **実装**：Codexが実装・テストし、実験が必要なら実行仕様v2を書いて`experiment_specs`に挙げる。Codex自身は実データの重い計算を直接実行しない。
2. **途中commit**：`--run-experiments`で実験候補がある場合だけ、ランナーが今夜の変更を夜間用ブランチへ「実装」としてcommitする。仕様の`NIGHTLY_HEAD`をこのcommitへ置き換えた写しを記録ディレクトリの`experiment-specs/`に保存し、その写しをハーネスへ渡す。
3. **実験**：既存のDockerハーネスで実行・収集する。未完了・失敗があればここで止め、まとめは行わない。
4. **まとめ**：全実験が完了したら、Codexをもう一度起動する（記録は`writeup-`付きのファイル）。実験の出力フォルダを読み、研究リポジトリの決まり（AGENTS.md等）に従って実験メモ・HTMLレポートを作る。コード変更と再計算は禁止。最終出力は`result.analysis`に保存し、Dailyの「実験後のAI考察」、朝のSlack投稿、PR本文に載せる。まとめが失敗しても実験結果は台帳に残るので、ジョブは失敗にせず`result.analysis_error`に理由を残す。
5. **最後のcommit**：まとめで増えた変更を「実験結果の記録」としてcommitし、元のブランチへ戻す。

### スリープ防止

2026-09-29と10-02の夜は、Macがバッテリー駆動で眠ったまま、一瞬の起動（DarkWake）の間にジョブを取得した。Codexは何も実行できず、次の起動時にクラウドとの生存確認切れで停止した（`pmset -g log`で確認）。現在はジョブの開始から終了まで`caffeinate -i -s -m -w <ランナーのPID>`でスリープを止める。ただし`-s`はAC電源のときだけ有効で、バッテリー駆動で蓋を閉じたときのスリープは防げない。夜間はAC電源につなぎ、`pmset repeat`等で開始前に起動させておく。

実験のNotion/Slack同期は既存autonomy設定に従う。`--run-experiments`を使う際は、そのstateの配送設定も確認する。夜間Dailyの公開は別途`nightly report --publish`で行う。

## レビューと保存・復元

`nightly show`の`result.directory`に次を保存する。

- `job.json`・`prompt.txt`：実行したTaskと指示。
- `events.jsonl`・`stderr.log`・台帳のexit_code：実行イベントと終了結果。
- `final.json`：Codexの最終JSON。形式・件数・文字数をローカルで再検証。
- `changes.patch`・`worktree-status.txt`：元commitからの差分と作業状況。Gitが無視するファイルはpatch対象外。
- `review.json`：正常経路のbrief・試験報告・実験の対応。中断時は台帳とログを参照。

夜間に増えたファイルも差分へ含めるため、それらだけintent-to-addする。変更そのものは研究リポジトリの夜間用ブランチに残り、朝にPRになる。ログは合計32MiBを超えたら停止する。ただし定期検査なので瞬間的な超過はあり、OSのディスククォータではない。

`nightly report`の再呼び出しは保存済みDailyを返す。`--refresh`を付けると現在の台帳から再生成し、変更がある場合だけ新revisionを保存する。旧版を保持し、Codexや実験は再実行しない。後から`--publish`を付ける場合も同じDailyを配送し、新版を無意味に増やさない。配送失敗・UNKNOWNはoutboxで扱い、COMPLETEDと別に`result.daily.sync`で確認する。Dailyの日付はジョブのJST予定日。

バックアップには夜間台帳とログ・差分・レビュー・実装レポートの写しを含める。夜間記録の合計上限は128MiB。研究リポジトリの夜間用ブランチとGit無視ファイルは対象外なので、必要な作業成果は別途保全する。復元時は未完了・待機・保留の夜間ジョブをUNKNOWNにし、元環境の実行との二重起動を防ぐ。復元先でCodex・実験を自動再開しない。

## 今回の検証範囲

合成Gitリポジトリと模擬Codex実行ファイルを使用。2026-09-27の夜間用ブランチ方式では、未commit変更での保留、同名ブランチでの保留、既存のuntrackedファイル・Git管理外データが見えて残ること、夜間の変更だけが本人名義で1件commitされ元のブランチへ戻ること、変更なしならブランチを消すこと、取消時も変更を残して戻ることを検証した。実プロセスとして起動し、正常終了、認証の拒否、枠不足、取消、期限、JSONL不正、最終出力欠落、元の未commit変更の保持を検証した。ジョブの同時取得、revision、古い試行の拒否、復元時の隔離、Dailyの冪等性も対象。

実Codexによる合成README編集・検証・ローカルDaily作成は[実機検証](nightly-live-check.md)で確認済み。追加クレジット・自動購入の無効は本人が確認した。[実Dockerへの接続](nightly-docker-live-check.md)も合成実験で確認済み。[Dailyの分離表示](daily-report-phases.md)により、実験前のCodexメモと実験後に確認した状態・数値を別欄に表示する。実験後のAI考察は未実施と明記する。実研究の作業・長時間の夜間連続運転・Notion/Slackへの新しい投稿はこの検証に含めていない。本運用の時刻・研究範囲・予算は引き続き未確定。
