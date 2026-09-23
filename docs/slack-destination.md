# Slackの通知先

2026-09-21、本人の指定「My Slack、research」に従い、接続先とチャンネルを確認して初回通知した。

- ワークスペース：My Slack / `T08EN0P4P1A`
- チャンネル：#research / `C0C34HYK7UK`（公開・非アーカイブ）
- 配送先別名：`slack:research`
- [初回通知](https://myslack-0fo8027.slack.com/archives/C0C34HYK7UK/p1789990606624319)
- Message timestamp：`1789990606.624319`
- Event ID：`7e7fbff923b74e81e7c4dbb6b7d583c7f80a5921b330bd481d773b12941ef861`

DCLD尺度比較の過去結果4条件の概要・評価条件・注意点・Notionの詳細リンクを送信した。元CSV・研究コードは添付していない。
送信前にチャンネルが空であることを確認。outboxの配送試行を取得し、Slack MCPから投稿した。
送信成功応答に加え、該当時刻の投稿を読み戻し、投稿先・イベントID・Notionリンクを確認した。
読み取りツールは投稿の表ブロックを返さなかったため、表部分の読み戻し照合は未実施。
リクエスト、応答、読み戻し結果をSQLiteの配送履歴に保存。NotionとSlackの状態はいずれもSUCCEEDED。

対話中の初回通知であり、Research OSのHTTPアダプター・Slack Bot・Webhook・背景での自動通知は未実装。

## 専用アプリと明示送信（2026-09-21追加）

- アプリ名: Research Agent
- App ID: A0C3D0KCQ1X
- 設定画面: https://api.slack.com/apps/A0C3D0KCQ1X/incoming-webhooks
- Incoming Webhooks有効。My Slack / #researchへのインストール・URL発行完了。ローカル保存（0600）・実Webhook接続確認完了。
- 要求スコープはincoming-webhook。閲覧や履歴取得のスコープは要求しない。

設定後は以下を明示的に実行する。URLは非表示の入力欄に貼り付け、コマンド引数やチャットに書かない。

```sh
researchctl --state-dir .research-os/state slack configure --destination slack:research --team-id T08EN0P4P1A --channel-id C0C34HYK7UK
researchctl --state-dir .research-os/state slack send --destination slack:research
```

Webhookはstate-dir/secretsに0600で保存し、バックアップに含めない。復元後は再設定が必要。
URL内のteam IDを確認するが、チャンネルはURLから検証できないためSlackの認可画面で確認する。
送信先の変更は同じ別名では禁止。送信はPENDINGを最大1件処理し、定期実行はしない。
通知内容は実験ID・revision・検査状態・イベントIDの短い登録通知。先のMCP投稿の4条件表は今回のWebhook通知には含まない。
HTTP 200 / okを受付成功として記録する。WebhookはメッセージIDを返さないため外部IDは空欄で、閲覧照合済みとは扱わない。
通信中断・5xxなどはUNKNOWNで停止し、旧処理停止とSlack照合後にoutbox resolveで解決する。
429はRetry-Afterを保存し、自動再試行しない。FAILEDのみoutbox retryで再登録できる。
既にMCP経由で成功しているDCLG rev1は再送しない。

接続確認: 2026-09-21 21:22 JST、HTTP 200 / ok。Slack読取で#research、bot B0C45EDGX5E、message ts 1789993379.003809、確認用Check IDの一致を検証。定期送信は未設定。
