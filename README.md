# Research OS

[設計書](docs/research-os-v2-local-first-design.md)に基づく、Macローカルの研究記録システムです。
現在はPhase 1のローカル取り込みを実装しています。DCLG研究の2026-09-20の既存結果4条件を取り込み、照合済みです。

実装済み：過去の結果の取り込み、数値検査、出典ファイルの保全、定型レポート、SQLiteの取り込み履歴、成果物のハッシュ検査、相談用context、取り込み記録のバックアップ・復元。

未実装：実験実行、本人承認、worker、外部同期、Notion/Slack接続、Daily/Weekly。
本実験・外部送信・有料API呼び出しは行いません。設計書の最初の完成条件にはまだ達していません。

## 起動

Python 3.14系に固定しています（`.python-version` と `requires-python`）。処理本体は標準ライブラリのみで動きます。

```bash
uv sync --locked
uv run researchctl doctor
uv run python -m unittest discover -s tests -v
```

`uv sync --locked` は開発用のruff・tyもインストールします。バージョンはpyproject.tomlとuv.lockで固定しています。
ビルド時にはsetuptoolsの取得が必要です。

## 開発時の検証

```bash
uv run ruff format --check src tests
uv run ruff check src tests
uv run ty check
uv run python -m unittest discover -s tests -v
```

整形を適用するときは `uv run ruff format src tests` を使います。
ruff・tyともにPython 3.14を対象とし、`src` と `tests` を検査します。
設定の参照：[ruff公式](https://docs.astral.sh/ruff/configuration/)、[ty公式](https://docs.astral.sh/ty/reference/configuration/)。

## 合成データでの確認

以下の例は研究結果ではありません。例示用の数値2と4を取り込みます。
テスト用の状態ディレクトリを指定してください。既定の保存先はGit管理外の `~/.local/share/research-os` です。

```bash
uv run researchctl --state-dir /tmp/research-os-demo import-results examples/historical/import.json
uv run researchctl --state-dir /tmp/research-os-demo status
uv run researchctl --state-dir /tmp/research-os-demo verify
uv run researchctl --state-dir /tmp/research-os-demo context build
```

`import-results` はレポートの保存先を表示します。同じID・revision・内容の再取り込みは既存記録を返します。
内容が変わった場合はrevisionを増やしてください。元の出典・検査結果を上書きしません。
検査不適合でも証拠を保存し、終了コード2を返します。入力形式の誤りなど処理できない場合は終了コード1です。

現在の取り込み形式は[例](examples/historical/import.json)を参照してください。設計書の実行仕様YAMLとは別の形式です。
実研究の入出力を確認するまでは、この形式への変換アダプターは確定しません。

- `runs` は予定した全条件を列挙します。欠測の条件も残してください。
- 各指標ファイルはmanifestと同じディレクトリ配下の相対パスで指定します。
- 指標名・単位・評価器・比較グループが全runで一致し、全数値が有限の場合だけ平均を出します。
- 比較グループは取り込み元が指定する値です。実際の条件の同等性を自動判定した証拠にはなりません。
- 集計方法は現在 `mean` のみです。他の方法を黙って平均に置き換えません。
- 取り込みは過去の結果の記録です。承認済み実行や実験成功として扱いません。
- ローカル保存はバックアップや権限分離の保証ではありません。

取り込んだ出典・summary・reportは生成時のハッシュと照合できます。`context build` も照合後に生成します。
生成ファイルを本人メモとして直接編集せず、考察は別の文書に残してください。

次に必要な情報と受け入れ条件の状況は[実装状況](docs/implementation-status.md)に記録しています。

## DCLGの結果を探す

`uv run researchctl discover-dclg '<研究リポジトリのパス>'` で、実験メモとmanifestに記録された出力を探索します。
研究コードやモデルを実行せず、状態DBを作らずに候補をJSONで表示します。
出力の存在とCSVの行数照合は行いますが、研究上の数値の正しさや実験成功を判定するものではありません。
指定された研究の確認結果は[DCLG調査記録](docs/dclg-discovery.md)にあります。

## DCLGの保存済み比較を取り込む

```bash
uv run researchctl --state-dir .research-os/state import-dclg-unit-comparison \
  '/Users/yuhei/Desktop/Research/Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings'
uv run researchctl --state-dir .research-os/state verify
uv run researchctl --state-dir .research-os/state context build
```

このアダプターは2026-09-20のDCLG比較形式専用です。LaBSE/XLM-R × none/unitを1件の過去実験・4条件として保存します。
4条件をまとめた平均値は作らず、1言語除外の中央値とBY補正件数、66ペアの平均相関と共有分野順列検定のp値を分けて表示します。

auditの出典ハッシュ、CSVの行数・言語と分野の組、モデル・正規化・split・検定条件、比較表と元の集計値を照合します。
不一致・欠測があれば取り込みを停止し、部分的な成功として登録しません。評価コードは読み取るだけで実行しません。
現行コードが実験時のハッシュと異なる場合、この実験の調査で特定したcommit `156c0b4` の同じファイルを読み、ハッシュ一致を必須とします。
取得したコードと実測結果の出典は成果物内に保存します。現行HEADや過去commitを、実験時の全体の実行commitと推測することはありません。

研究リポジトリは変更しません。今回の保存先 `.research-os/state` はGit管理外です。
既定の保存先とは異なるため、状態確認・context・バックアップにも同じ `--state-dir` を指定してください。
同じ結果は重複登録されず、変更された出典を取り込む場合は新しい `--revision` が必要です。

## バックアップと復元

```bash
uv run researchctl --state-dir /tmp/research-os-demo backup /tmp/research-os-demo-backup
uv run researchctl --state-dir /tmp/research-os-restored restore /tmp/research-os-demo-backup
uv run researchctl --state-dir /tmp/research-os-restored verify
```

バックアップ先と復元先は、まだ存在しないディレクトリを指定します。
SQLiteのbackup APIで一貫した台帳を取得し、対応する出典とレポートをハッシュ付きで保存します。
復元時はハッシュとDBの整合性を検査し、成果物の参照先を復元先に合わせます。
contextは再生成できます。現在の対象は取り込み記録のみで、将来の実行中プロセスを復元する機能ではありません。
同じ端末内のバックアップでは端末故障に備えられないため、実運用の保存先は別途決定します。
