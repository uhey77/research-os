# research-os の変更履歴

機能追加や修正の PR では、利用者にとって何が変わるかを「未リリース」に追記する。リリース時にその項目をバージョンと公開日付きの見出しに移し、同じ内容を GitHub Release に掲載する。

## 未リリース

## [v0.1.0](https://github.com/uhey77/research-os/releases/tag/v0.1.0)（2026-11-30）

- `researchctl import-results` で実験結果の JSON を取り込み、`researchctl verify` で保存した成果物のハッシュを照合できる。結果は Markdown・HTML のレポートにまとめられ、設定に応じて Notion と Slack に研究記録や日次報告を届けられる。
- 夜間タスクを Git のコミットにひも付けて登録し、予定の変更、取り消し、実行結果の確認ができる。Codex の作業結果と、設定した Docker 実験の結果を記録できる。
- Cloudflare Workers と D1 を使う夜間タスクの受付 API を追加した。タスク本文は研究リポジトリに置き、D1 には Git の参照、予定、実行状態を保存する。
