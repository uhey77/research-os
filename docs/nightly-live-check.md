# 実Codexによるローカル夜間ランナーの確認

確認日：2026-09-22。[現在地](current-state.md) / [操作手順](nightly-local-runner.md)

## 結果

**合成Taskで、実CodexのREADME編集 → 差分・ログ保存 → ローカルDaily作成まで成功した。** 本研究の実験・夜間の定期起動・外部投稿はこの確認の対象外。

本人から追加クレジット・自動購入が無効であることを確認済み。ランナーの事前検査でChatGPT認証と必要なCLIオプションを確認し、workspace-write・承認拡大なし・5分の期限で実行した。

| 確認内容 | 結果 |
|---|---|
| Task | 検証用READMEへ指定の日本語セクションを追加 |
| 実Codex終了 | 終了コード0、JSONLのturn.completedを確認 |
| 変更範囲 | 専用cloneのREADME.mdのみ |
| Codexによる検証 | verify_readme.pyの成功表示を、終了コード0のcommand_executionイベントで照合 |
| ランナー外での検証 | README本文の完全一致、検証コードの保持、差分ファイル一覧を確認 |
| 元リポジトリ | ファイルのSHA-256、HEAD、Git状態が一致。未commit編集・untrackedファイルを保持 |
| 成果物 | JSONL、最終JSON、差分patch、作業状況、review.jsonを保存 |
| Daily | 1件だけ保存。再呼び出しで同じ記録を返し、成果物ハッシュ検査成功 |
| 最終ジョブ状態 | COMPLETED |
| 実験・配送 | 実験0件、同期はLOCAL_ONLY。Notion/Slackへ投稿なし |

元のuntrackedファイルが専用cloneへ混入していないことも確認した。検証対象は隔離した合成リポジトリであり、Research OS本体や実研究の作業ファイルをCodexの編集対象にはしていない。

## 初回で見つかった不具合と修正

初回はREADME編集と検証コマンドが成功したが、最終JSONのnext_actions・limitationsが空配列だった。生成時のJSON Schemaは空配列を許し、ローカルのDaily入力検査は1件以上を要求していたため、取り込みがUNKNOWNで停止した。

修正では生成時のSchemaにも必須配列のminItems、配列件数・文字列長の上限を設けた。指示にも「次の作業や限界がない場合、その旨を文章で記載する」と明記した。ローカル検査を緩めたり、モデルが返していない考察を補ったりしていない。空配列拒否の回帰テストも追加した。

初回の終了コード・完了イベント・元ファイルの保持・プロセスグループの消滅を確認し、実験がないことを照合してFAILEDとして閉じた。初回の台帳と成果物は保持。修正後は新しい合成リポジトリと独立stateで再確認し、成功した。

成功した試行では、Codexの最初のヒアドキュメント操作が一時ファイル制限で失敗した後、一時ファイルを使わない操作で完了した。sandbox権限は拡大していない。

## 保存先と再現

- 初回の記録：`.research-os/live-nightly-check-01/`
- 成功した試行：`.research-os/live-nightly-check-02/`
- 判定記録：上記成功ディレクトリの`receipt.json`
- 再現スクリプト：[check_live_nightly.py](../scripts/check_live_nightly.py)

再現する場合は、未作成の検証ディレクトリを指定する。実Codexの利用枠を消費するため、通常のテストスイートには含めていない。

```sh
.venv/bin/python scripts/check_live_nightly.py \
  --subscription-only-confirmed \
  --root .research-os/live-nightly-check-NEW
```

スクリプトは合成リポジトリを作り、本人作業を模した未commit変更を残してから、固定commitの専用cloneでTaskを実行する。実験実行や外部公開のフラグは渡さない。検査に失敗した場合は停止し、同じジョブを自動再試行しない。

## 到達点と残る確認

今回の修正後、通常テストは138件中137件成功、実Docker専用1件skip。ruffの整形・lint、ty、git diff --checkも成功。

実Codexを用いたローカル単発実行は確認できた。その後の[実Docker接続確認](nightly-docker-live-check.md)も完了した。その後にCloudflare受付、Mac常駐・復帰処理、Slack依頼受信へ進む。実Codexが稼働中のMac再起動・スリープ・通信断、アカウント利用枠不足、長時間の夜間運用は今回の実機検証に含めていない。
