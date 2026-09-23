# 多言語埋め込み研究リポジトリの確認

確認日：2026-09-21。読み取りとハッシュ・CSV行数の照合のみ実施。研究プログラムは実行していません。

対象：`/Users/yuhei/Desktop/Research/Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings`

調査時HEAD：`3c8bd3ca6e3c36858d88f97d3875780aef672891`。作業ツリーに変更はありませんでした。

2026-09-23補足：以下は初回取り込み対象を探した時点の調査記録。選んだDCLD尺度比較は研究全体の一部であり、対象を限定しない。[研究全体の範囲](research-scope.md)を参照。

## 見つかった結果

- `experiments/logbook/`：実験メモ18件。
- `artifacts/massive_*/`：manifest 32件。manifestに列挙された出力の存在と、宣言のあるCSVの行数を照合。今回の探索で不一致は検出しませんでした。
- `experiments/logbook/assets/`：公開用にまとめた比較表・図・検証記録。
- 元データ・埋め込み・分類器は取り込まず、研究リポジトリも変更していません。

## 最初の取り込み候補

最新の実験メモ：`experiments/logbook/2026-09-20_dcld-unit-external-validation.md`。
ユーザーが4条件の取り込みを承認。Research OSに過去の結果として1件・4条件を登録しました（新規実験の実行承認とは別です）。

実験は、中心化したベクトルの長さをそろえた場合のDCLDと検索性能の関係を、従来条件と比較したものです。
LaBSE / XLM-R と正規化 none / unit の4条件を分離する必要があります。
ここでnoneは中心化前のrawではなく、中心化後に長さを変えない条件です。

小さな比較表：
`experiments/logbook/assets/2026-09-20_dcld-unit-external-validation/comparison.csv`（4行）。

元の結果は次の配下にあります（`<model>` は `labse` または `xlmr`）。

```text
artifacts/massive_v1.1_12langs_132b8d68/retrieval/<model>/pool-mean_layer-last_len-128/test-to-test/
  dcld_external_validation_manifest.json              # 従来条件
  dcld_external_validation_*.csv
  dcld_external_validation_unit/train/
    dcld_external_validation_manifest.json            # 単位ベクトル条件
    dcld_external_validation_*.csv
```

4条件それぞれについて、manifestの行数とCSVを照合しました。

| ファイルの種類 | 行数／条件 |
|---|---:|
| held_out_locale_details | 216 |
| held_out_locale_summary | 12 |
| pair_specific_details | 1,188 |
| pair_specific_summary | 66 |

`audit.json`記載のデータ・設定29ファイルはすべてSHA-256が一致しました。
コード4ファイルのうち3ファイルは現行版と一致しました。
`src/dclg/dcld_external_validation.py`は現行版と異なりますが、記録のハッシュはcommit `156c0b4`のファイルと一致しました。
後続commit `7cad223`にはキャッシュの設定・入力検証に関する変更があります。
これは評価コード1ファイルの対応確認であり、実験時の全作業ツリーがそのcommitだったという証明ではありません。
audit中の「再計算済み」という記録は過去の実験によるもので、今回再計算したという意味ではありません。

## コードと入出力

`src/dclg/dcld_external_validation.py`の処理は、保存済みtrainの中心ベクトルとtestの検索成績を読み、
1言語除外・2言語別の結果CSVとmanifestを出力します。
`Taskfile.yaml`の `retrieval:external-validation-unit` は以下を呼びます。

```bash
uv run python -m dclg compute-dcld-external-validation --config configs/default.yaml --domain-permutations 5000 --centroid-normalization unit
```

上記は既存の実行経路の説明であり、今回実行していません。
対象研究のPythonは3.13系、依存はpyproject.tomlで固定されています。
Research OSの探索にはその環境をロードせず、標準ライブラリだけを使用します。
実行時間・CPU・メモリの現時点での実測、有料API利用の網羅確認は未実施です。

## 取り込みアダプターで守る点

- モデル・正規化条件・split・候補範囲・言語集合・分野集合を保持する。
- 1言語除外の12行と2言語別の66行は異なる評価単位として扱う。
- 比較表の中央値・平均・検定結果を、現在の汎用取り込みの単一平均に置き換えない。
- 保存済みCSVとmanifestの出典を保持する。元のモデル実行や順列検定を呼ばない。
- 主検定と参考検定を区別し、現在のHEADを実験時のコードcommitとして記録しない。
- 実験の日時はログの記録として扱い、開始・終了時刻や承認履歴を推測しない。

## 再探索

Research OSから `researchctl study multilingual-embedding-geometry discover <研究フォルダ>` でJSON形式の候補一覧を取得できます（2026-09-23までのコマンド名は `discover-dclg`）。
このコマンドは研究コードを実行せず、状態DBも作成しません。
今回の機械可読な結果はGit管理外の `.research-os/discovery/dclg.json` と `dclg-audit-check.json` に保存しています。

## 取り込みの検証

`import-dclg-unit-comparison`（現在は `study multilingual-embedding-geometry import-dcld-unit-comparison`）を実装し、`.research-os/state` に保存しました。
データ・設定29ファイル、実験時のハッシュに一致するコード4ファイル、元ログと公開用の表・auditを含む出典を保存しています。
生成したspec・summary・reportを合わせ、ハッシュ対象は41ファイル（別途record.json）です。

- 元の12言語×18分野、66ペア×18分野と4条件の対応を検査。
- 4条件ごとの平均・中央値・BY補正件数・主検定pを既存比較表とmanifestへ照合。
- 同じコマンドを再実行し、重複登録されないことを確認。
- 保存済み41ファイルのハッシュを検査。
- 実データのバックアップを別ディレクトリへ復元し、成果物との対応を再検査。
- 研究用のモデル推論・順列検定は再実行していません。元リポジトリは変更していません。

レポートの場所は取り込みコマンドの出力、相談用文脈は `.research-os/state/context/latest.md` です。
同じ端末内の確認用バックアップは `.research-os/backups/dclg-2026-09-20-import-rev1` にあります。
