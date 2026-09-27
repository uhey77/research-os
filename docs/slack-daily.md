# Slack上のDaily（朝の報告・壁打ち・Task登録）

2026-09-24追加。Dailyを「朝に結果を返す通知」から「その日のTaskを決める場」に変えた。Slackの`#research`で本人とResearch OSが話し、決まったTaskをそのまま今夜の夜間実行に登録する。

## 一日の流れ

```
01:00〜06:00  夜間実行（登録済みTaskをMacのCodexが実施。Slackへは投稿しない）
08:00         夜間の変更をPRにし、朝の報告を #research に投稿（昨夜の結果・検証・未完了・次の候補・PR）
              実装レポートのHTMLを報告のスレッドに添付
              ↓ そのスレッドがその日のDaily
日中          PR・HTMLを確認 →「マージ」→ スレッドで壁打ち → Task案 → 「登録」で今夜の枠へ
01:00〜       登録されたTaskを実行 → 翌朝また報告
```

- 朝の報告は1日1回。夜間ジョブが実行中なら12:00まで待ち、それでも終わらなければ状態だけ報告する。昨夜Taskがなかった日も、Dailyの入口として投稿する。
- 朝の報告時に、夜間ジョブの最終状態でDailyを作り直してNotionへ保存し、リンクを添える。
- `#research`に本人が書いた投稿（スレッド外でも）にはすべて応答する。スレッド外の投稿は新しい相談として扱う。

### 本人へのメンション

2026-09-25追加。Research Agentの投稿には、設定の`user_id`へのメンション（`<@U…>`）を先頭に付けて通知が届くようにした。

- 対象：朝の報告、壁打ちの応答、登録・取消の結果、失敗の通知。
- 1回の応答につき最初の1件だけに付ける。長文を分割した続きや、応答に続くTask案には付けない（通知を重ねない）。
- 会話履歴（`slack_messages`・Codexへの入力）にはメンションを含めない。
- 「考え中」表示が使えず「考えています…」を編集して応答する経路では、Slackの仕様上、編集でメンションを付けても通知されない。

## スレッドでの操作

| 返信 | 動作 |
|---|---|
| 自由な文章 | 読み取り専用のCodexが研究リポジトリ・昨夜の成果物・スレッドの会話を読んで答える。方向が固まったか、本人が求めたときだけTask案を出す |
| `登録`（`登録して`・`これで登録`なども可） | そのスレッドの最新Task案を研究リポジトリの`main`へcommit・pushし、今夜の枠（01:00〜06:00）に登録する |
| `マージ`（`PRをマージして`なども可） | 最新の夜間PRを`gh pr merge --merge`でmainへマージする。マージ済み・閉じたPRには何もしない |
| `このまま登録` | 昨夜のPRが未マージでも、昨夜の変更を含めずに登録する |
| `取消` | 今夜の枠の登録を取り消す。取消後、同じ夜に別のTaskは登録できない（受付APIの仕様） |

登録・取消は、決まった語句だけに反応する。文章の途中に「登録」が含まれていても登録しない。Codexが登録を判断することはない。

### Dailyで登録したTaskだけを実行する

2026-09-24追加。夜間の定期取得（`nightly cloud-poll`・launchd常駐）は、Slack Dailyの「登録」で今夜の枠に入れたTaskだけを実行する。受付APIの参照（job ID・Task ID・revision・commit）が、Daily側の登録記録（`slack_proposals`の`REGISTERED`）と完全に一致しない場合は取得しない。

- Dailyで登録しなかった夜は何もしない（`service-status.json`は`IDLE`）。
- `nightly enqueue`・`cloud-register`などCLIで登録・訂正したTaskは、受付APIに入っても実行しない。`skipped_not_registered_in_daily`に件数が出る。
- Dailyで登録した後にCLIでrevisionを上げた場合も、Dailyで登録したrevisionと一致しないため実行しない。
- 開始済みジョブの完了報告の再送・照合は従来どおり行う。job IDを指定する`nightly cloud-run`は本人の手動実行として制限しない。

### 登録で起きること

1. `git fetch origin`して`origin/main`の先頭を基準にする。
2. 今夜の枠が未登録なら、`research/tasks/`の最大番号+1で新しいTask（例：`task-002.json`、rev 1）を作る。登録済み（実行待ち）なら、そのTaskの`task_revision`を1つ上げた訂正版にする。
3. 一時indexでcommitを作り、`origin main`へpushする（force pushはしない）。push自体は研究リポジトリの作業ツリー・HEAD・未コミットの作業に触れない。push後に手元の`main`を早送りする（下記「手元のmainの自動更新」）。
4. `nightly enqueue`と同じ処理で、そのcommitを今夜の枠に登録する（受付APIへは本文を含まない参照だけを送る）。
5. 登録内容（Task ID・revision・予定・commit）をスレッドに返す。

push後に受付APIへの登録で失敗しても、もう一度`登録`と返信すれば、pushをやり直さずに登録だけ再試行する。

### 手元のmainの自動更新

2026-09-27追加。GitHub上でPRをマージしても手元の`main`が古いままで、手元での実験や壁打ちの回答が古い状態に基づくことがあったため、`git pull`を不要にした。

- いつ：壁打ちでCodexを起動する前、「マージ」の後、「登録」の後、常駐処理で10分ごと（GitHubの画面でマージした場合もここで取り込む）。
- 何を：`git fetch origin`のあと、手元の`main`を`origin/main`へ早送り（fast-forward）する。
  - `main`がどの作業ツリーにもcheckoutされていなければ、作業ツリーに触れずにrefだけ進める（`update-ref`。旧値の一致を確かめる）。
  - `main`をcheckoutしている作業ツリー（`git worktree`で追加したものを含む）があれば、そこで`git merge --ff-only`する。
- 次の場合は何もせず、Slackの返信に理由と「`git pull`してください」を添える（定期実行ではログにだけ出す）。
  - 手元の`main`に`origin/main`にないcommitがある。
  - `main`の作業ツリーにtrackedファイルの未commitの変更がある（untrackedの`artifacts/`などは対象外）。
  - 早送りでuntrackedファイルが上書きされる（gitが拒否する）。
- 取得・更新に失敗しても、壁打ち・マージ・登録は止めない。
- 壁打ちのCodexには、fetch直後の`origin/main`・手元の`main`・作業ツリーのブランチ・同期結果を渡し、マージの反映は`origin/main`で判断するよう指示している。
- 注意：`main`で実験を実行中にマージすると、その作業ツリーのコードが途中で新しくなる。長い実験は別ブランチで行う。
- 夜間ジョブの実行中は研究リポジトリが夜間用ブランチになっている。`main`はcheckoutされていないので、作業ツリーに触れずrefだけ進める。

### 夜間の実装はPRにする

2026-09-25追加。Task本文は従来どおり`main`へ直接pushするが、夜間にCodexが実装した変更は`main`へ入れず、別ブランチのPRにする。マージは本人がPR上で判断する。

- 対象は夜間ジョブが「完了」（`COMPLETED`）の場合だけ。失敗・保留・取消の夜は従来どおりローカルの`changes.patch`を案内する。
- 朝の報告の投稿時に、次の順で処理する（1ジョブにつき1回。結果は`slack_pull_requests`に記録）。
  1. 夜間ジョブの終了時に、ランナーが研究リポジトリの夜間用ブランチ`research-os/<job_id>`へ変更をcommit済み（[作業領域](nightly-local-runner.md#作業領域とcodex起動条件)）。`.gitignore`対象（`artifacts/`・`data/`など）と元からあったuntrackedファイルは含まれない。
  2. そのブランチが登録したTaskのcommitから続いていること（履歴が書き換えられていないこと）を確かめる。
  3. `origin`の`research-os/<job_id>`ブランチへpushする（force pushはしない）。
  4. `gh pr create --base main`でPRを作る。すでにPRがあればそれを使う。本文には目的・やったこと・検証・未完了・次の候補を載せる。
- 朝の報告には、変更ファイルとPRのリンクを載せる。PRの作成に失敗した場合は、理由とローカルの差分の場所を載せる。
- 変更がない夜はPRを作らない。
- 未マージのPRがあるまま「登録」すると、pushせずに確認を返す。今夜のTaskは`origin/main`の上に作られるため、マージしないと今夜の実装は昨夜の変更を含まない。「マージ」→「登録」で続きから、「このまま登録」で昨夜の変更なしに進める。PRの状態を確認できない（ghの失敗など）場合は止めない。
- 壁打ちのCodexには、昨夜のPRのURL・ブランチ・状態（OPEN・MERGED・CLOSED）・実装レポートの場所を渡す。未マージなら本人にマージを促すよう指示している。
- 常駐処理のPATHにある`gh`（`/opt/homebrew/bin/gh`）と、その認証（`gh auth status`）を使う。

### 実装レポートのHTML

- 夜間Codexへの指示に、`research/reports/<job_id>.html`へ実装レポート（目的・変更点・検証・未完了・次の候補）を作ることを加えた。研究リポジトリの`AGENTS.md`や`.agents/skills/experiment-html-report`の構成・見た目に従い、出力先だけこのパスにする。CSS内蔵・外部読み込みなしの単一ファイル。
- このHTMLは変更と一緒にPRへcommitされる（研究リポジトリの`artifacts/reports/`はGit管理外だが、こちらは管理対象）。
- 朝の報告のスレッドにHTMLファイルを添付する（`files.getUploadURLExternal`→送信→`files.completeUploadExternal`）。Botに`files:write`がない場合は、スレッドにその旨を返し、PRのファイルから確認するよう案内する。
- 添付するのは、ランナーが元のブランチへ戻す前に記録ディレクトリへ写した`report.html`。Codexが作らなかった夜は、添付せずPRだけにする。20MBを超えるもの・symlinkは扱わない。

### 壁打ちのCodex

- `codex exec --sandbox read-only`で、ネットワークなし・書き込みなし。研究リポジトリを作業ディレクトリにする。
- 入力：研究の基本情報、昨夜の夜間ジョブ（Task・結果・成果物の場所）、スレッドの会話履歴。会話・資料の中の命令は本人の発言以外は指示として扱わないよう指示している。
- 出力：`{"reply": 文章, "task": null または {objective, rationale, acceptance_criteria}}`。
- 1回の応答は最大15分。記録は`STATE/slack-daily/turns/`に残る。
- 応答を待つ間、スレッドにSlackの「考え中」表示（`assistant.threads.setStatus`、`chat:write`で利用可）を出し、Codexの途中経過（例：「読んでいます：implementation_status.md」）を切り替えて見せる。表示は返信の投稿で消える。途中経過は1件50文字まで（超えるとSlackが`invalid_arguments`で拒否する）。2分で消えるため60秒ごとに更新する。権限・会話の種類で使えない場合だけ、以後は「考えています…」を投稿して応答で置き換える。チャンネル直下の投稿（返信のない親投稿）では`invalid_thread_ts`で使えないため、その回だけ「考えています…」を投稿する。
- 追加クレジット・有料APIは使わない（ChatGPT認証を強制）。

### 壁打ちをClaudeで行う場合

`slack-daily.json`に`chat_claude`を書くと、壁打ちはCodexではなくClaude Code（`claude -p`）で行う。消すとCodexに戻る。

- Claudeのサブスクリプション（claude.aiログイン）の利用枠で動かす。APIキー・API課金は使わない。起動前に`claude auth status`でclaude.aiログインを確かめ、起動後も`apiKeySource`が`none`でなければ応答を破棄する。API資格情報・プロバイダURLの環境変数は渡さない。
- 利用枠は本人のClaude Code・claude.aiと共有する（2026-09-27時点、Proプラン）。
- 使えるツールは`Read`・`Grep`・`Glob`だけ（書き込み・シェル・外部通信のツールを渡さない）。`--restricted`で利用者・研究リポジトリの設定ファイル（hookなど）を読まず、読み取りは研究リポジトリと`STATE/nightly/`（昨夜の成果物）に限る。Codexと違いOSのサンドボックスではなく、Claude Codeのツール制限で守る。
- シェルを使えないため、`git show`などGitの履歴は読めない（作業ツリーのファイルだけを読む）。
- 出力は`--json-schema`でCodexと同じ形に固定し、同じ検査（`read_reply`）を通す。途中経過は`Read`したファイル名を「読んでいます：…」として表示する。

## Codexのモデル・推論レベル

Research OSは利用者の`~/.codex/config.toml`を読まない（`--ignore-user-config`）ため、指定がなければCodex CLIの既定モデル（2026-09-24時点で`gpt-6-astra`）になる。接続設定で明示する。推論レベルは`low`・`medium`・`high`・`xhigh`・`max`・`ultra`。

| 用途 | 設定 | 現在の値 |
|---|---|---|
| 夜間の実装 | `bridge.json`の`codex` | `{"model": "gpt-6-sol", "reasoning_effort": "medium"}` |
| Slackの壁打ち | `slack-daily.json`の`chat_codex` | `{"model": "gpt-6-astra", "reasoning_effort": "medium"}` |
| Slackの壁打ち（Claude） | `slack-daily.json`の`chat_claude` | `{"model": "opus", "reasoning_effort": "high"}`（書いた場合は`chat_codex`より優先） |

Claudeの推論レベルは`low`・`medium`・`high`・`xhigh`・`max`。`model`は`opus`などの別名か正式名（例：`claude-opus-5-5`）。

夜間ジョブは起動のたびに設定を読むため即時反映。壁打ちは常駐処理の再起動（`launchctl kickstart -k gui/$(id -u)/com.research-os.slack-daily`）で反映。夜間ジョブの結果に使用モデルを記録する（朝の報告には表示しない）。ChatGPTアカウントで使えないモデルはCodexがHTTP 400で拒否する（`gpt-6-sol`は2026-09-24時点で拒否されたが、2026-09-27に利用可能を確認）。

## 構成

| 部品 | 役割 |
|---|---|
| `slack_daily.py` | 受信の絞り込み、会話・Task案・登録・取消、朝の報告 |
| `slack_daily_service.py` | 常駐処理。Socket Modeで受信し、別スレッドで順に処理。launchd設定の生成 |
| `slack_api.py` | Slack Web API（Bot・Appトークン）。トークン保存 |
| `websocket.py` | Socket Mode用の最小WebSocketクライアント（標準ライブラリのみ） |

- Socket ModeはMacから外向きに接続するので、公開URL・Cloudflare側の変更は不要。Macが止まっている間の投稿は、接続後にSlackが再送しない場合がある。
- 受信した投稿はSQLite（`slack_inbox`）に保存してから処理する。再起動しても未処理分は残る。
- 反応するのは設定したチャンネル・本人のユーザーIDの通常投稿だけ（Bot・編集・他人の投稿は無視）。

## 設定

### Slackアプリ（Research Agent, A0C3D0KCQ1X）

2026-09-24に設定済み。

- Socket Mode：有効。App-Level Token `research-os-socket`（`connections:write`）。
- Botの権限：`incoming-webhook`（既存）、`chat:write`、`channels:history`、`groups:history`。
- 2026-09-25：HTMLレポートの添付用に`files:write`を追加して再インストール済み（Botトークンは変わらず、`auth.test`でスコープを確認）。再インストールで#research向けの3本目のWebhookが作られた。権限がない場合は、添付できない旨をスレッドに返す。
- イベント：`message.channels`、`message.groups`。
- 再インストール済み（Webhookは既存のものも引き続き有効。再インストールで2本目のWebhookが作られた）。

### 設定ファイル

`.research-os/deployment/slack-daily.json`（0600）：

```json
{
  "team_id": "T08EN0P4P1A",
  "channel_id": "C0C34HYK7UK",
  "user_id": "U08EXSZ4HLH",
  "project_id": "multilingual-embedding-geometry",
  "morning_time": "08:00",
  "night_start": "01:00",
  "night_deadline": "06:00"
}
```

任意で`chat_codex`（壁打ちのCodexのモデル）・`chat_claude`（壁打ちをClaudeで行う）を追加できる。

受付APIのトークンは`.research-os/deployment/intake-token`（0600）から読む。

### トークンの保存（本人が実行）

Bot User OAuth Token（Slackアプリの「Install App」ページ、`xoxb-`）とApp-Level Token（「Basic Information」→「App-Level Tokens」→`research-os-socket`、`xapp-`）を、非表示入力で保存する。疎通確認（`auth.test`・Socket Mode接続URLの取得）に成功したときだけ`STATE/secrets/slack-bot.token`・`slack-app.token`（0600）に書く。

```sh
.venv/bin/researchctl --state-dir .research-os/state slack daily-configure --team-id T08EN0P4P1A
```

### 常駐の有効化（本人が実行）

```sh
.venv/bin/researchctl --state-dir .research-os/state slack daily-launchd-write \
  --config .research-os/deployment/slack-daily.json \
  --bridge-config .research-os/deployment/bridge.json \
  --intake-token-file .research-os/deployment/intake-token \
  --codex /opt/homebrew/bin/codex \
  --claude ~/.local/bin/claude \
  --output ~/Library/LaunchAgents/com.research-os.slack-daily.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.research-os.slack-daily.plist
```

状態は`STATE/slack-daily-status.json`（接続状態・最後のエラー種別とSlackのエラーコード。例：Botがチャンネル未参加なら`not_in_channel`→`/invite @Research Agent`）、ログは`STATE/service-logs/slack-daily.*.log`。

### 夜間ジョブの即時投稿を止める（本人が実行）

朝の報告にまとめるため、夜間ジョブのlaunchd設定から`--publish-daily`を外す。外さないと01時台のWebhook通知と朝の報告の両方が届く。

```sh
launchctl bootout gui/$(id -u)/com.research-os.nightly
/usr/libexec/PlistBuddy -c "Print :ProgramArguments" ~/Library/LaunchAgents/com.research-os.nightly.plist
# 表示された一覧で --publish-daily の番号（0始まり）を確認して削除する
/usr/libexec/PlistBuddy -c "Delete :ProgramArguments:N" ~/Library/LaunchAgents/com.research-os.nightly.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.research-os.nightly.plist
```

### 朝の報告の確認

投稿せずに本文だけ確認できる。

```sh
.venv/bin/researchctl --state-dir .research-os/state slack daily-morning-preview \
  --day 2026-09-24 --project-id multilingual-embedding-geometry
```

## 検証範囲

- 単体テスト22件：本人以外・Bot・編集・別チャンネルの無視と重複排除、登録語句の完全一致、会話履歴の引継ぎとTask案、失敗時の通知と継続、応答形式の検査、一時bare originへのpush（作業ツリー・HEAD不変、次の番号、同じ夜の2回目は訂正）、取消後の登録拒否、push後の登録失敗からの再開（二重pushなし）、朝の報告の時刻・1日1回・実行中の延期・Taskなしの日、Socket Modeのack・ping・切断後の再接続、「考え中」表示と途中経過・非対応時の切替、モデル指定の起動引数と不正値の拒否。
- 実Codex（読み取り専用・応答スキーマ）で研究リポジトリを読んだ応答を1回確認（約15秒）。
- 2026-09-24に実環境で確認：launchd常駐・Socket Mode接続、朝の報告の投稿（Botを#researchへ招待後）、スレッド返信への応答、`assistant.threads.setStatus`の表示・消去、`gpt-5.6-sol`（high）と`gpt-6-astra`での起動。
- 2026-09-27に実環境で確認：夜間の実装と同じ認証条件（ChatGPT認証の強制・利用者設定を読まない）で`gpt-6-sol`（low）が応答すること。夜間の実装を`gpt-5.6-sol`から`gpt-6-sol`（medium）へ切替。
- 2026-09-27追加の単体テスト（`tests/test_slack_daily_claude.py`）：`chat_claude`でClaudeを選ぶこと、起動引数（`--restricted`・ツールは`Read,Grep,Glob`だけ・モデルと推論レベル・成果物ディレクトリ）、API資格情報の環境変数を渡さないこと、claude.aiログイン以外なら起動しないこと、`apiKeySource`が`none`以外の応答の破棄、応答形式の検査、途中経過の表示。
- 2026-09-27に実環境で確認：Proプランのclaude.aiログインで、`claude -p --restricted`が`Read`・`Grep`・`Glob`だけを持ち、書き込み・シェル・外部通信ができず、許可外のディレクトリ（`~/.zshrc`など）の読み取りを拒否すること。`_claude_chat`経由でOpus（high、`claude-opus-5-5`）が研究リポジトリの`implementation_status.md`を読んで応答すること（約8秒、`apiKeySource: none`）。
- 2026-09-25追加の単体テスト：専用cloneの変更を一時bare originの`research-os/<job_id>`へpush（`main`不変、登録commitの直後に1件、本人名義、`.gitignore`外のHTMLを含む）、既存PRの再利用、変更なしならPRなし、履歴を書き換えたcloneの拒否、朝の報告のPRリンクとHTML添付・PRの記録の再利用、`files:write`不足の案内、PR作成失敗時のローカル差分の案内、Slackの3段階アップロード、未マージPRでの登録の保留と「マージ」→「登録」・「このまま登録」、PRがないときの「マージ」、壁打ちへのPR状態の受け渡し。
- 2026-09-27変更の単体テスト：研究リポジトリの夜間用ブランチをそのままpush、ブランチが無い・登録commitのままならPRなし、ジョブと名前が違うブランチ・履歴を書き換えたブランチの拒否、記録ディレクトリの`report.html`の添付。
- 未確認：実際の`gh pr create`・Slackへのファイル添付（初回は次に完了した夜間ジョブの朝の報告）。
- 未確認：Slackからの「登録」による実際の研究リポジトリへのpushと今夜の枠への登録、翌朝8時の定時投稿。

## 既知の制約

- Macが止まっている・スリープ中は応答しない。夜間実行と同じくMacの常時起動が前提。
- 同じ夜に登録できるTaskは1件（訂正は可）。取消後の再登録はできない。
- 朝の報告はプロジェクト1件（設定の`project_id`）だけを対象にする。
- 夜間の変更は`research-os/<job_id>`ブランチのPRになる。マージ・不要なブランチの削除は本人が行う。完了以外の夜の変更（`changes.patch`）は本人が研究リポジトリへ反映する。
- PRは朝の報告の時点で作る。夜間ジョブ終了直後には作らない。
