# Notionの保存先

2026-09-21、大学アカウントで接続先を確認して作成。Research Homeはワークスペース直下のプライベートページとして作成した。

- アカウント：g212603718@edu.teu.ac.jp
- ワークスペース：山田祐平さんのスペース
- Workspace ID：`e2bf46eb-69cd-81bf-b312-0003a8f360dc`
- [Research Home](https://app.notion.com/p/3e2f46eb69cd817ebbefdd6d7f7d0d64)
- Home page ID：`3e2f46eb-69cd-817e-bbef-dd6d7f7d0d64`

| 保存先 | Database ID | Data source ID |
|---|---|---|
| [実験結果](https://app.notion.com/p/d50fcba051ae4f1382cb404004f1a833) | `d50fcba0-51ae-4f13-82cb-404004f1a833` | `9ab50b03-0517-4dbd-8336-99ad73366e7a` |
| [タスク](https://app.notion.com/p/a9482e695255499a9eeb74180e258f69) | `a9482e69-5255-499a-9eeb-74180e258f69` | `545412f3-84df-4f78-9388-e926e1be4ee3` |
| [振り返り](https://app.notion.com/p/650d9498487b498ebb246748f8c5b88b) | `650d9498-487b-498e-bb24-6748f8c5b88b` | `ef805633-d363-4b8c-b52d-27187ff9afa1` |

## 作成した構成

実験結果は `Project ID` と `Experiment ID` で識別し、`Revision`、記録種別、実行・検査状態、条件数、指標・単位・比較条件、観測・同期日時、考察・レビュー状態、出典ハッシュ、配送イベントIDを保持できる。

タスクは種類・状態・優先度・期限・本人メモを持つ。振り返りはDaily/Weekly・対象期間・生成日時・元データ観測日時・判断待ち・本人コメント・研究時間（分）を持つ。両DBの `Experiments` は実験結果への一方向リレーション。

ホームには本人の問い・目標・メモ欄と、最終同期時点の情報である旨を記載した。各実験ページの本文は今後「自動レポート」と「本人メモ」を分け、本人の欄を同期対象外にする。

## 検証と残作業

- Notion接続の本人情報で大学アカウントとWorkspace IDを確認。
- 作成結果で各DBのスキーマと関連先を確認し、ホームを再取得して3DBの配置を確認。
- 保存先のみを作成。実研究の結果レコードはまだ登録していない。
- CodexのNotion接続による作成であり、Research OSのHTTPアダプター・Internal connection・自動同期は未設定。
- 次回は上記IDを再取得してスキーマを確認し、送信範囲と認証方式を確定して接続する。
- プロパティ名は同期処理用に英語、選択肢は日本語。ID対応や重複防止は今後の同期実装で検証する。

## 初回の実結果登録（2026-09-21）

- [DCLGの比較結果](https://app.notion.com/p/3e2f46eb69cd81b589a1d75fc7da2c0b)
- Page ID：`3e2f46eb-69cd-81b5-89a1-d75fc7da2c0b`
- Project ID：`dclg` / Experiment ID：`DCLG-2026-09-20-UNIT-COMPARISON` / Revision：1
- 配送先別名：`notion:research-home`（data source IDに固定済み）
- Event ID：`9e32b0463f9433c7099a5b83c41eb945004f93daff5c55a7df0cfb65971571db`
- Snapshot hash：`21b12f39ac0a62fd760e381d5b61e4f3e2e6ff2b161b49da029ecd172dcbc1d1`
- 送信範囲：本人の指定により、4条件の集計値・評価条件・検査結果・定型レポート。元CSV・研究コードは添付しない。
- 大学アカウントを再確認し、実験IDで既存ページがないことを照合して作成。
- 作成後に全文・数値表・プロパティ・親data sourceを読み戻して照合。同期時刻の記録後にも本文を再確認。
- 本人メモを別セクションに配置。Review Statusは初回の未確認として作成し、同期時刻更新時には変更しなかった。
- Notionの日時プロパティは分精度、本文に元の取り込み日時を保持。
- SQLiteに成功と確認済みページID、読み戻し記録を保存。自動HTTP同期の接続とは別。

## 専用HTTP接続の作成（2026-09-21）

本人の承認後、大学ワークスペースでアクセストークン方式のResearch Agent接続を作成。
接続ID: 3e2f46eb-69cd-814a-8359-0027657f4f93。
設定画面: https://app.notion.com/developers/connections/3e2f46eb-69cd-814a-8359-0027657f4f93
コンテンツの読み取り・更新・挿入を有効化し、「実験結果」DBへのアクセス付与と更新完了をUIで確認。コメント・エージェント機能は無効、ユーザー情報なしを選択。
トークンのローカル保存は本人の非表示入力待ち。登録直後同期の有効化とHTTP実接続の検証は未完了。

専用トークンのローカル保存完了。2026-09-21に実験結果DBのHTTPアクセスと既存ページの同値プロパティ更新・読み戻しを検証し、登録直後同期を有効化済み。トークンの値は文書に記録しない。
