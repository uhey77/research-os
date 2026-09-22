# 承認型実行の準備

2026-09-22追記：本文は当初の候補登録機能の説明です。設定済み範囲のDocker実行は別の `autonomy run` で提供します。[現在の運用手順](autonomy-operations.md)を参照してください。既定Coordinatorとexperiment checkは承認済み実行を意味しません。

実行仕様v2を保存・再検査する `experiment register/list/check` を追加した。過去結果取り込みとは独立し、承認や実験成功を捏造しない。実験を起動するコマンド・承認の発行コマンドはまだ提供しない。

```sh
.venv/bin/researchctl --state-dir .research-os/state experiment register /absolute/path/spec.json
.venv/bin/researchctl --state-dir .research-os/state experiment list
.venv/bin/researchctl --state-dir .research-os/state experiment check PROJECT EXPERIMENT --revision 1
```

`register`は固定commitの存在、commit内の依存ロック、入力manifestと各入力ファイルのSHA-256、条件数・並列数・時間・費用・ネットワーク方針を確認する。成功するとREADY_FOR_APPROVALとして候補を保存する。この状態は実行許可ではない。

仕様は設計書6.3のJSON形式。追加必須項目:

- `environment_lock_path`: 固定commit内の依存ロック相対パス。作業ツリーのファイルではなくGitオブジェクトを検査する。
- `output_directory`: リポジトリ外の未使用出力先の絶対パス。
- `inputs.manifest`: 絶対パス。内容は `{"files":[{"path":"/absolute/input", "sha256":"64桁のハッシュ"}]}`。入力なしの場合は明示的に空配列。

完全な40桁commit SHA、正のrevision、展開済みで一意のrun key、条件件数と一致するmax_runs、並列1、正のmax_elapsed_seconds、費用0、ネットワーク無効、AI解析無効、自動再試行0を要求する。未知のトップレベル項目やapproved:trueを拒否する。

正規化JSONのSHA-256と仕様全文をSQLiteのexperiment_proposalsに保存する。同じID・revisionの異なる内容は登録できない。checkでは保存内容・依存ロック・manifest・入力を再検査する。成功した再検査でも、現在はOS権限分離とRunnerが未接続のためBLOCKED・executable:false・終了コード3となる。

## 保証できる範囲

本実装は候補の固定と変更検出を行う。同一OSユーザーのAgentから承認台帳やControllerを保護する機能ではない。Gitでコードを特定しているが、入力の隔離コピー、固定作業領域作成、依存環境の再構築、実行プログラムの検証、ネットワーク遮断、プロセス停止・復帰照合はこれから実装する。共有SQLiteは承認台帳として扱わない。

設計書6.5に「本人が実行する承認経路と、Codex・Analystの作業領域を分ける」とある。この境界を構築・検証するまで承認・実験起動を有効にしない。

## 検証

一時Gitリポジトリと架空入力で、冪等登録・仕様変更時のrevision要求・入力変更検出・固定commit参照・偽承認拒否・上限検査・保存内容変更検出・バックアップ復元を検証。実研究のコマンドは起動していない。

## Runnerの共通部分

runner.pyに固定commitのGit blobからコードを配置し、ハッシュ確認後の入力を独立コピーするstageを追加。リンク・サブモジュールは未対応として拒否する。Git archiveの置換属性を使わず、保存されたblobを読み出す。ファイルの読み取り専用化は誤変更防止でありOS隔離の保証ではない。

Coordinatorは実行アダプターに本人承認・期限・取消・環境・ネットワーク・プロセス隔離の検証を委ねる。標準アダプターは全実行を拒否する。テストだけで偽プロセスアダプターを注入する。CLIからの実験起動は未提供。

SQLiteに実行試行とイベントを記録し、全仕様を1試行として重複投入を拒否。条件は順に投入し、失敗したら残りを止める。経過時間上限と停止要求を検査し、実行中ハンドルのstopを呼ぶ。停止・起動の結果が不明ならUNKNOWNとして後続投入を禁止。復元時のSTARTING/RUNNINGもUNKNOWNにする。全条件の終了コード0でもCOLLECTINGとし、成果物未検証をCOMPLETEDと表示しない。

固定コピー・重複抑止・条件失敗・期限超過・停止要求・起動中断・復元時隔離を模擬アダプターで検証（全92テスト成功）。実プロセスの隔離・子プロセス停止・スリープ復帰・依存環境の再構築は未検証。本人は当面の手動起動方式を選択済み。専用OSユーザーは作成せず、本Runnerの実起動機能の追加は保留する。日常の結果登録にはexperiment register/checkを必要としない。
