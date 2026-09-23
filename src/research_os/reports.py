"""Deterministic reports: facts, provenance and explicit gaps."""


def line(value):
    return str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def render_report(record):
    if record["summary"].get("kind") == "daily":
        return render_daily(record)
    if record["summary"].get("kind") == "dclg-unit-comparison":
        return render_dclg_report(record)
    spec, summary = record["spec"], record["summary"]
    executed = record.get("execution")
    rows = [
        f"# {line(spec['experiment_id'])} / revision {spec['revision']}",
        "",
        "記録種別：Research OSによる自動実験。各コマンドの終了後に出力を検査しました。"
        if executed
        else "記録種別：過去の結果として取り込み。Research OSによる実行・承認の記録ではありません。",
        f"取り込み日時：{record['imported_at']}",
        f"取り込みID：{record['snapshot_hash']}",
        "",
        "## 問い・条件",
        line(spec["question"]),
        "",
        "条件は実行前の固定仕様に記録しています。"
        if executed
        else "以下の条件は取り込み時の申告です。実験前に固定されていたことは検証していません。",
        f"評価器：{line(spec['evaluation']['evaluator_revision'])}",
        f"比較条件：{line(spec['evaluation']['comparison_group'])}",
        "",
        "## 観測された事実",
        f"数値検査：{summary['validation_status']} / 有効 {summary['valid_runs']} / 予定 {summary['planned_runs']}",
        f"主要指標：{line(spec['evaluation']['metric'])} / 単位：{line(spec['evaluation']['unit'])}",
        f"平均：{summary['value'] if summary['value'] is not None else '未集計（欠測または不一致あり）'}"
        if summary["aggregation"] == "mean"
        else "条件別に表示します。条件間の集計は行いません。",
        "",
        "| Run | 条件 | 値 | 検査 | 保存済み出典 |",
        "|---|---|---|---|---|",
    ]
    for run in summary["runs"]:
        rows.append(
            f"| {run['run_id']} | {line(run['condition'])} | {run['value'] if run['value'] is not None else '欠測'} | "
            f"{line('; '.join(run['errors']) or '適合')} | {run['evidence'] or 'なし'} |"
        )
    rows += [
        "",
        "出典ファイルのSHA-256と元の場所はsummary.jsonに保存しています。",
        "",
        "## AIによる解釈",
        "未実施。",
        "",
        "## まだ言えないこと",
        "数値検査は、研究上の正しさや条件の申告内容を保証しません。",
        "固定仕様と実行記録はexecution-spec.json・execution.jsonに保存しています。環境イメージの内容の正しさは別途確認が必要です。"
        if executed
        else "元の実行時刻・終了コード・コードcommit・依存環境・入力データは、この取り込み形式では検証していません。",
        "欠測・不一致のあるrunを除外して平均を計算することはありません。",
        "",
        "## 次の実験候補",
        "未登録。" if executed else "未登録。実験は実行していません。",
        "",
        "## 本人の考察・判断",
        "別の本人メモに記録してください。このファイルは生成物です。",
        "",
    ]
    if executed:
        rows.insert(5, f"実行ID：{executed['attempt_id']} / code commit：{executed['code_commit']}")
    return "\n".join(rows)


def render_context(records, generated_at, deliveries=None):
    rows = [
        "# 研究の現在地",
        "",
        f"生成日時：{generated_at}",
        "Notionメモの取得日時：未取得（接続未設定）",
        "以下はローカルに保存した研究記録です。",
        "外部同期：配送台帳を参照。実サービスの現在の状態は再取得していません。"
        if deliveries is not None
        else "外部同期：この文脈には配送台帳が含まれていません。",
        "",
        "## 直近の観測結果",
    ]
    for record in records:
        spec, summary = record["spec"], record["summary"]
        value_text = (
            "4条件を個別に照合（条件間の平均なし）"
            if summary.get("kind") == "dclg-unit-comparison"
            else "Daily（数値集計なし）"
            if summary.get("kind") == "daily"
            else f"{summary['value']} {line(spec['evaluation']['unit'])}"
        )
        rows += [
            f"- {line(spec['project_id'])}/{line(spec['experiment_id'])} rev {spec['revision']}: "
            f"{summary['validation_status']} / {value_text}",
            f"  - 問い：{line(spec['question'])}",
            f"  - 取り込み日時：{record['imported_at']}",
            f"  - 証拠：{record['artifact_path']}/report.md",
        ]
        if deliveries is not None:
            matching = [
                d
                for d in deliveries
                if (d["project_id"], d["experiment_id"], d["revision"])
                == (spec["project_id"], spec["experiment_id"], spec["revision"])
            ]
            if not matching:
                rows.append("  - 配送：未登録")
            for delivery in matching:
                rows.append(
                    f"  - 配送：{line(delivery['destination'])} / {delivery['status']} "
                    f"/ 台帳更新 {delivery['updated_at']} "
                    f"/ 外部ID {line(delivery['external_id'] or '未確認')}"
                )
        if summary.get("kind") == "dclg-unit-comparison":
            for condition in summary["conditions"]:
                metrics = condition["metrics"]
                rows.append(
                    f"  - {condition['model']}/{condition['centroid_normalization']}: "
                    f"1言語除外ρ中央値={metrics['held_rho_median']:.6f}、BY q<.05={metrics['held_by_q_lt_0_05']}/12；"
                    f"66ペア平均ρ={metrics['pair_rho_mean']:.6f}、共有分野順列両側p={metrics['pair_shared_domain_p']:.6f}"
                )
            rows.append(
                "  - 各相関は18分野。5,000回の保存済み順列検定、seed 42。条件間の相関差の検定は未実施。"
            )
    rows += [
        "",
        "## 本人が決めたこと",
        "未取得。",
        "",
        "## まだ言えないこと",
        "研究計画・判断メモは未取得です。数値の検査結果と研究上の結論は異なります。",
        "",
        "## 次の候補",
        "未登録。実行は未承認。",
        "",
    ]
    return "\n".join(rows)


def render_dclg_report(record):
    summary = record["summary"]
    rows = [
        "# DCLD尺度比較（2026-09-20）：ベクトル長をそろえた条件と従来条件",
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


def render_daily(record):
    summary = record["summary"]
    rows = [
        f"# Daily / {record['spec']['experiment_id']}",
        "",
        "ローカル台帳に基づく研究状況です。外部サービスの現況を再取得したものではありません。",
        "",
        "## 観測された事実",
    ]
    rows += ["- " + line(item) for item in summary["observations"]] or ["新しい記録はありません。"]
    if "planning" in summary:
        rows += ["", "## 実験後に確認した実行状態・結果"]
        rows += ["- " + line(item) for item in summary["execution_observations"]]
    rows += [
        "",
        "## 実験後のAI考察" if "planning" in summary else "## AIによる解釈",
        *["- " + line(item) for item in summary["findings"]],
        "",
        "## 今回の報告を受けた確認事項" if "planning" in summary else "## 次の実験候補",
        *["- " + line(item) for item in summary["next_actions"]],
        "",
        "## まだ言えないこと",
        *["- " + line(item) for item in summary["limitations"]],
        "",
    ]
    if "planning" in summary:
        planning = summary["planning"]
        rows += [
            "## 実験前のCodexの判断・作業記録（参考）",
            "",
            f"Task {line(planning['task_id'])} / revision {planning['task_revision']}",
            "実験前に作成された記録です。『未実行』『次に実行』などは当時の状況を表します。",
        ]
        if planning["brief"]:
            for title, key in (
                ("当時の判断", "findings"),
                ("当時の次の候補", "next_actions"),
                ("当時の限界", "limitations"),
            ):
                rows += [
                    "",
                    "### " + title,
                    *["- " + line(item) for item in planning["brief"][key]],
                ]
        else:
            rows += ["実験前のCodexメモは保存されていません。"]
        rows += [
            "",
            "### Codexが報告した事前検証",
            *["- " + line(item) for item in planning["tests"]],
        ]
        if not planning["tests"]:
            rows += ["事前検証の報告はありません。"]
    rows += [
        "",
        "## 本人の考察・判断",
        "Notionの本人メモに記録してください。",
    ]
    return "\n".join(rows) + "\n"
