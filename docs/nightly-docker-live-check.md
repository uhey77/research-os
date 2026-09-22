# 実CodexとDockerハーネスの接続確認

確認日：2026-09-22。[現在地](current-state.md) / [README編集の実Codex確認](nightly-live-check.md)

**実Codexによる仕様準備 → 実Dockerでの合成実験 → 結果収集・検査 → ローカルDaily作成まで成功した。** 実研究のデータ・有料API・Notion/Slackへの投稿は使用していない。

## 確認した経路

1. 独立した合成リポジトリに、実験コード・入力・仕様テンプレートをcommitした。
2. 元のリポジトリに本人作業を模した未commit編集・untrackedファイルを残した。
3. 夜間ランナーが専用cloneで実Codexを起動。Codexは実験を直接実行せず、仕様JSON・入力manifestを生成してcommitとハッシュを確認した。
4. Codex終了後、ランナーが設定済み範囲・時間予算を確認し、固定仕様をDockerハーネスへ渡した。
5. 合成計算と隔離検査を実Dockerで実行し、指標・ログ・実行receiptを保存した。
6. 実験台帳と夜間ジョブの対応を照合し、ローカルDailyを作成した。

## 結果

| 項目 | 検証結果 |
|---|---|
| Docker | Docker Desktopを起動。Engine 29.8.0へ接続 |
| 実行環境 | 既存のPython 3.13イメージを完全なSHA-256 IDで固定。pull・buildなし |
| 制限 | CPU 1、メモリ512MiB、同時1件、実験上限60秒・日次予約60秒 |
| 合成計算 | (2 + 4) / 2 = **3.0** |
| 数値検査 | VALID、予定1件・有効1件 |
| 実験状態 | COMPLETED、コンテナ終了コード0・停止済み |
| 夜間ジョブ | COMPLETED、実験仕様ハッシュ・attempt IDとの対応を確認 |
| 保存 | 自動実験1件とDaily1件。全保存成果物のハッシュ検査成功 |
| Daily再作成 | 同一記録を返し、重複生成なし |
| 元の作業 | ファイルSHA-256・HEAD・Git状態が一致。未commit編集とuntrackedファイルを保持 |
| 外部配送 | outbox登録0件、DailyのsyncはLOCAL_ONLY |

実験内の検査で、コード・入力への書き込みが拒否されること、外部ネットワークへの接続が失敗すること、ホストの検証用環境変数とDockerソケットが渡っていないことを確認した。Docker inspectでもnetwork none・read-only root filesystemを照合した。

実験ID：`SYNTHETIC-DOCKER-001`
attempt ID：`274c5289-8e18-4fd2-a246-85f83a020a73`
イメージ：`sha256:8d9d0b8bcf6506481eae4907c18f5e3e7902e629f5f6d684f9e7c32e85e3ddf0`

## 保存先と再現

- 検証用stateと成果物：`.research-os/live-nightly-docker-check-01/`
- 全体の判定記録：同ディレクトリの`receipt.json`
- 実験・Dailyの保存先：receiptの`experiment_report`・`daily_report`
- 再現スクリプト：[check_live_nightly_docker.py](../scripts/check_live_nightly_docker.py)

```sh
.venv/bin/python scripts/check_live_nightly_docker.py \
  --subscription-only-confirmed \
  --root .research-os/live-nightly-docker-check-NEW
```

未作成の専用ディレクトリ、起動済みDocker、ローカルの`python:3.13-slim`イメージが必要。実Codexのサブスク利用枠を消費する明示的な検証であり、通常テストからは実行しない。スクリプトの整形・lint・型検査を確認した。今回、Research OS本体のコード変更はなく、実運用検証スクリプトと文書を追加した。

終了した検証コンテナとstateは証拠確認のため保持している。本研究の設定・定期タスク・外部配送設定は変更していない。

## 検証時に見つかったDailyの制約（分離表示は修正済み）

Dailyの「観測された事実」は実験完了後の台帳を参照し、VALIDと実行COMPLETEDを表示する。一方、AIによる解釈・次の候補はCodex終了時のbriefをそのまま保存するため、「実験未実行」「これからランナーで実行」といった**実験前の記述が残る**ことを確認した。

その記述は後の実験結果に基づく考察ではない。成功した実験の根拠は観測事実と実験レポートを参照する。その後、[Dailyの分離表示](daily-report-phases.md)を実装し、この検証データのDailyをrevision 2へ再生成した。実験前の記録は参考欄、結果は検証済みの観測欄に表示する。結果を使って新しいAI考察を生成する工程は未実装。

今回確認したのはローカル単発の正常経路。夜間の定期起動、Cloudflare受付、Mac再起動・スリープ・通信断をまたぐ復帰、実研究での妥当性は未検証。
