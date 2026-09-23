# 研究リポジトリごとのTask管理

2026-09-22。本人の希望に合わせ、**Task本文の原本は各研究リポジトリに置き、GitHubで変更履歴を管理する**方針へ変更した。Research OS自身のリポジトリには管理用の実装とひな形を置く。[現在地](current-state.md) / [Mac接続](mac-cloud-bridge.md)

対象リポジトリではRQ1〜RQ3・実装・記録・論文を含む研究全体を扱う。DCLD比較だけに限定しない。[研究範囲とTaskの選び方](research-scope.md)を参照。

## 置き場所

```text
研究リポジトリ/
├── research/
│   └── tasks/
│       ├── task-001.json
│       └── task-002.json
├── 研究コード
└── README.md
```

[Taskひな形](../examples/research-tasks/task-001.json)を研究リポジトリの`research/tasks/task-001.json`にコピーし、projectと内容を記入する。Task IDとファイル名は一致させる。

```json
{
  "schema_version": 1,
  "project_id": "my-research",
  "task_id": "task-001",
  "task_revision": 1,
  "objective": "何を実装・検証するか",
  "rationale": "なぜ取り組むか、判断の経緯",
  "acceptance_criteria": "何が確認できれば完了とするか"
}
```

本文3項目は各1〜12,000文字、ファイル全体は64KiB以内。実行予定や状態は本文と分ける。日々の状態更新のたびに研究リポジトリへ自動commitする設計ではない。

## 保存先の役割

| 保存先 | 保存する情報 |
|---|---|
| 研究リポジトリ（Mac・GitHub） | Task本文、revision、研究コード、変更履歴 |
| Macの接続設定 | projectからローカルrepositoryへの対応、実行を許可したcommit |
| Cloudflare | project / Task / jobのID、revision、Task相対パス、commit、実行予定・期限・状態、完了の受領情報 |
| Macの状態ディレクトリ | 展開済みTask、ログ、差分、実験出力、Daily、接続台帳、認証情報 |

Cloudflareに`objective`・`rationale`・`acceptance_criteria`を渡すとAPIは拒否する。WorkerはGitHubへ本文を取りに行かない。IDや相対パスから研究名がわかる可能性はあるので、その命名も保存範囲に含まれる。完了・手動照合のnoteには研究結果の本文を貼らず、状態確認の記録にとどめる。

研究TaskをGitHubへpushすると、そのリポジトリの閲覧者も読める。研究内容に合った公開範囲のリポジトリを使い、認証情報・元CSV・実行ログをTaskファイルに混ぜない。この機能はGitHubの公開設定を変更しない。

## 実行に渡すまで

1. 研究リポジトリでTaskを編集する。訂正時は`task_revision`を増やす。
2. Taskと対象コードをcommitし、通常の研究リポジトリ運用でGitHubへpushする。
3. Macの接続設定の`projects.PROJECT.code_commit`へ、その完全なSHAを指定する。
4. Research OSで、本文を含まない受付用JSONを生成する。

```sh
.venv/bin/researchctl --state-dir STATE nightly task-reference \
  --config /absolute/bridge.json \
  --project-id my-research --task-id task-001 --job-id night-20990101 \
  --not-before '2099-01-01T01:00:00+09:00' \
  --deadline '2099-01-01T06:00:00+09:00' \
  --output /absolute/task-reference.json
```

時刻は説明用。実運用の時刻は別途決める。生成コマンドはGitを読み取り、ローカルJSONを作るだけで、登録・push・Codex起動はしない。Task自身にcommit SHAを書かないため、自分自身のSHAを更新し続ける必要はない。

生成したJSONを受付APIのPOST `/v1/jobs`へ渡す。訂正は、未取得PENDINGに限り、新revision・新commitの参照を`/v1/jobs/:id/revise`へ渡す。コードだけを更新して実行し直す場合も、Task revisionを増やして実行条件の変更を記録する。受付への自動送信・GitHub webhookはまだ実装していない。

## 実行時の照合

Macは、クラウド参照のcommitがローカルの許可設定と一致することを確認し、そのcommitの`research/tasks/Task-ID.json`をGitから直接読む。Task ID・project・revisionを照合して、既存のローカル夜間ジョブ形式へ展開する。Task本文と研究コードは同じcommitに固定する。

作業ツリーの未コミット編集や別branchの現在の内容は使わない。Taskファイルのsymlink、存在しないファイル、別project、未許可commit、不一致revisionは取得前に拒否する。必要なcommitがMacになければ停止し、自動fetchやbranch切り替えはしない。

GitHub pushは履歴共有のための通常運用であり、この実装がpush済みかを自動検証するわけではない。現在は安全側に固定commitを設定する方式で、常に最新branchを自動採用する機能はない。

## 互換性と検証

クラウド受付JSONを`schema_version: 2`へ変更した。以前の本文入りschema 1は拒否する。HTTPパスは`/v1/...`のまま。既存の手動ローカル`nightly register`用JSONは従来のschema 1を維持する。

schema 2導入時点ではクラウド未配置だったため、本番データの移行は発生していない。現在は検証用projectで[配置・接続確認済み](cloudflare-deployment.md)。過去のローカル検証DBや接続台帳をそのまま新しい本番へ持ち込まない。旧形式の未完了記録がある場合は照合してから別stateで検証する。

Git参照のテスト10件を追加し、Python全182件中181件成功・実Docker専用1件スキップ。Node側15件では本文の拒否、D1の参照保存、MacがGit内のTaskを読み模擬Codex・Daily・完了受領へ進むHTTP結合を確認。本人指定の多言語埋め込み研究リポジトリに手順とコピー用テンプレートを追加した。この時点では実行用Task登録・Cloudflare配置は未実施。その後の検証用配置は上記記録を参照。

## 最初の導入先

本人が指定した「Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings」リポジトリへ、project ID `dclg`で導入した。`research/tasks/README.md`と`research/tasks/templates/DCLG-TEMPLATE.json`を追加し、既存README・進捗メモへ入口を追記。編集中だった進捗メモの内容と未追跡の相談資料は保持した。テンプレートは実行対象の直下ではなくtemplates内に置き、具体的な研究Taskを勝手に登録しない構成にしている。

Task参照の登録・訂正・取消・照会は[受付操作CLI](intake-cli.md)を参照してください。

2026-09-23：project IDを研究名に合わせ`multilingual-embedding-geometry`へ変更。Taskは`research/tasks/task-001.json`、テンプレートは`templates/TEMPLATE.json`。研究コードのPythonパッケージ名`dclg`と過去記録は変更しない。

2026-09-23：研究計画のRQ1〜RQ3を対象とするTaskガイドへ修正。`dclg`は既存記録と対応するproject IDとして保持し、DCLD専用という意味には使わない。
