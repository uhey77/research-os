"""multilingual-embedding-geometry研究：2026-09-20のDCLD尺度比較（4条件）の記録種別。"""

from research_os.domain.models.kinds import RecordKind

# 保存済みsummaryのkindと一致させる（取り込み済みの記録の表示に使う）。
KIND = "dclg-unit-comparison"
TITLE = "DCLD尺度比較（2026-09-20）：ベクトル長をそろえた条件と従来条件"


class UnitComparison(RecordKind):
    """モデル×正規化の4条件を個別に照合した記録。条件間の平均は持たない。"""

    def notion_title(self, record):
        return TITLE

    def context_value(self, record):
        return "4条件を個別に照合（条件間の平均なし）"

    def context_details(self, record):
        rows = []
        for condition in record["summary"]["conditions"]:
            metrics = condition["metrics"]
            rows.append(
                f"  - {condition['model']}/{condition['centroid_normalization']}: "
                f"1言語除外ρ中央値={metrics['held_rho_median']:.6f}、BY q<.05={metrics['held_by_q_lt_0_05']}/12；"
                f"66ペア平均ρ={metrics['pair_rho_mean']:.6f}、共有分野順列両側p={metrics['pair_shared_domain_p']:.6f}"
            )
        rows.append(
            "  - 各相関は18分野。5,000回の保存済み順列検定、seed 42。条件間の相関差の検定は未実施。"
        )
        return rows

    def notion_fields(self, record):
        summary = record["summary"]
        # spec.evaluationにcomparison_groupはなく、4条件は平均しない。
        return {
            "title": TITLE,
            "record_type": "過去結果の取り込み",
            "planned": summary["planned_conditions"],
            "valid": summary["validated_conditions"],
            "metric_value": None,
            "comparison_group": "モデル・正規化条件ごとに分離。4条件の平均なし",
            "analysis_done": False,
        }

    def report(self, record):
        summary = record["summary"]
        rows = [
            f"# {TITLE}",
            "",
            "記録種別：過去の結果として取り込み。実験の再実行・本人の実行承認を記録するものではありません。",
            "研究内の個別検証：DCLDの尺度と検索性能の関係を扱います。研究全体の目的・次のTaskを限定するものではありません。",
            "実験日：2026-09-20（元の実験メモの記録。従来条件の結果を再利用）。",
            f"取り込み日時：{record['imported_at']}",
            f"取り込みID：{record['snapshot_hash']}",
            "",
            "## 問いと条件",
            record["spec"]["question"],
            "",
            "MASSIVE v1.1、12言語・18分野。mean pooling、最終層、最大長128。",
            "trainの中心化済みベクトルとtest→testの全候補検索の保存済み結果を使用しています。",
            "noneは中心化後の長さを変えない条件、unitは中心化後の各ベクトルを長さ1にした条件です。",
            "両者とも中心化前のrawではありません。モデル・正規化条件の異なる値をまとめて平均しません。",
            "",
            "## 保存済みの観測結果",
            "",
            "| モデル | 正規化 | 1言語除外：ρ中央値（12言語） | BY q < .05（12言語中） | 2言語別：平均ρ（66ペア） | 共有分野順列検定の両側p |",
            "|---|---|---:|---:|---:|---:|",
        ]
        for condition in summary["conditions"]:
            m = condition["metrics"]
            rows.append(
                f"| {condition['model']} | {condition['centroid_normalization']} | {m['held_rho_median']:.6f} | "
                f"{m['held_by_q_lt_0_05']} / 12 | {m['pair_rho_mean']:.6f} | {m['pair_shared_domain_p']:.6f} |"
            )
        rows += [
            "",
            "各相関は18分野を単位とするSpearman順位相関です。順列検定は5,000回、seed 42、両側。",
            "1言語除外の多重検定はモデル・条件ごとの12検定にBY補正を適用。",
            "66ペアの平均相関の主検定は全ペアで同じ分野ラベルの入れ替えを使います。",
            "個別ペアのp値・BH値やペア別に独立した入れ替えによるp値は主結論に使いません。",
            "",
            "## 出典と今回の検証",
            summary["validation_scope"],
            "",
            "平均・中央値・件数を小さな保存済み表から照合しました。モデル推論や順列検定は再実行していません。",
            "表示だけ小数6桁に丸めています。元の精度の数値と全出典ハッシュはsummary.jsonに残しています。",
            "",
            "[元の実験メモ](sources/experiments/logbook/2026-09-20_dcld-unit-external-validation.md)",
            "[元の比較表](sources/experiments/logbook/assets/2026-09-20_dcld-unit-external-validation/comparison.csv)",
            "",
        ]
        for condition in summary["conditions"]:
            rows.append(
                f"- [{condition['model']} / {condition['centroid_normalization']} のmanifest]({condition['manifest']})"
            )
        rows += [
            "",
            "実験時に記録されたハッシュと一致する評価コードもrecorded-code/に保存しました。",
            "過去commitのファイルとの一致は、実験時の全作業ツリーや実行commitの証明ではありません。",
            "元の開始・終了時刻、終了コード、実行承認は未確認です。",
            "",
            "## AIによる解釈",
            "未実施。元の考察は出典の実験メモを参照してください。",
            "",
            "## まだ言えないこと",
            "検査の適合は研究上の正しさや新しい言語・データへの一般化を保証しません。",
            "この取り込みでは条件間の相関差を検定していません。相関と因果を区別してください。",
            "",
            "## 次の実験候補",
            "自動登録・実行はしていません。",
            "",
            "## 本人の考察・判断",
            "別の本人メモに記録してください。このファイルは生成物です。",
            "",
        ]
        return "\n".join(rows)
