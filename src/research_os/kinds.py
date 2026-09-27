"""記録種別ごとの違い（レポート本文・文脈・Notion項目・同期対象）をまとめる。

共通処理は `reports.kind_for(record)` で種別を選び、ここで定義した
メソッドだけを呼ぶ。研究固有の種別は `studies/` 配下に置く。
"""

import re
from datetime import datetime
from typing import TypedDict

from .clock import JST


def line(value):
    return str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")


class NotionFields(TypedDict):
    title: str
    record_type: str
    planned: int
    valid: int
    metric_value: int | float | None
    comparison_group: str
    analysis_done: bool


class RecordKind:
    """記録種別の基底クラス。既定値は数値1つを条件別に検査した結果を想定する。"""

    def report(self, record) -> str:
        raise NotImplementedError

    def syncable(self, record) -> bool:
        """登録直後のNotion・Slack同期の対象にするか。"""
        return True

    def notion_title(self, record) -> str:
        raise NotImplementedError

    def notion_date(self, record) -> str:
        """Notionの「日付」に入れる日（JST）。既定は取り込み日。"""
        return datetime.fromisoformat(record["imported_at"]).astimezone(JST).date().isoformat()

    def context_value(self, record) -> str:
        """研究の現在地（context）に1行で示す値。"""
        spec, summary = record["spec"], record["summary"]
        return f"{summary['value']} {line(spec['evaluation']['unit'])}"

    def context_details(self, record) -> list[str]:
        """研究の現在地に追加する補足行。"""
        return []

    def notion_fields(self, record) -> NotionFields:
        spec, summary = record["spec"], record["summary"]
        return {
            "title": self.notion_title(record),
            "record_type": "自動実験" if record.get("execution") else "過去結果の取り込み",
            "planned": summary["planned_runs"],
            "valid": summary["valid_runs"],
            "metric_value": summary["value"],
            "comparison_group": spec["evaluation"]["comparison_group"],
            "analysis_done": False,
        }


class ResultKind(RecordKind):
    """正規化した取り込み形式の結果と、Research OSが実行した自動実験の結果。"""

    def syncable(self, record):
        return record.get("record_type") == "AUTOMATED_EXECUTION"

    def notion_title(self, record):
        return "自動実験：" + record["spec"]["experiment_id"]

    def report(self, record):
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
            rows.insert(
                5, f"実行ID：{executed['attempt_id']} / code commit：{executed['code_commit']}"
            )
        return "\n".join(rows)


class DailyKind(RecordKind):
    """研究横断の日次記録。数値集計は持たない。"""

    def notion_title(self, record):
        return "Daily：" + record["spec"]["experiment_id"]

    def notion_date(self, record):
        # 夜間の結果を翌朝に保存するため、取り込み日ではなく対象日を使う。
        match = re.fullmatch(r"DAILY-(\d{4}-\d{2}-\d{2})", record["spec"]["experiment_id"])
        return match[1] if match else super().notion_date(record)

    def context_value(self, record):
        return "Daily（数値集計なし）"

    def notion_fields(self, record):
        return {
            **super().notion_fields(record),
            "record_type": "Daily",
            "metric_value": None,
            "analysis_done": bool(record["summary"].get("analysis_performed")),
        }

    def report(self, record):
        summary = record["summary"]
        rows = [
            f"# Daily / {record['spec']['experiment_id']}",
            "",
            "ローカル台帳に基づく研究状況です。外部サービスの現況を再取得したものではありません。",
            "",
            "## 観測された事実",
        ]
        rows += ["- " + line(item) for item in summary["observations"]] or [
            "新しい記録はありません。"
        ]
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
