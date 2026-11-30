"""記録種別ごとの違い（レポート本文・文脈・Notion項目・同期対象）をまとめる。

共通処理は `reports.kind_for(record)` で種別を選び、ここで定義した
メソッドだけを呼ぶ。研究固有の種別は `studies/` 配下に置く。
"""

import re
from datetime import datetime
from typing import TypedDict

from research_os.domain.models.clock import JST


def line(value):
    return str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def readable(value):
    """本人が読む文。commit SHA・SHA-256などの長いハッシュ値は先頭7文字に縮める。"""
    return re.sub(r"\b[0-9a-f]{40,64}\b", lambda m: m[0][:7], line(value))


# 夜間ジョブの状態の表示名。
JOB_STATUS = {
    "PENDING": "未開始",
    "CLAIMED": "開始準備中",
    "RUNNING": "実行中",
    "REPORT_PENDING": "報告の作成待ち",
    "COMPLETED": "完了",
    "HELD": "保留",
    "FAILED": "失敗",
    "CANCELLED": "取消",
    "UNKNOWN": "状態不明（要確認）",
}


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

    # Notionの自動レポート末尾に元データのハッシュを書くか（実験結果の出典照合用）。
    notion_provenance = True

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

    notion_provenance = False

    def notion_title(self, record):
        # 日付はプロパティにもあるが、一覧で読みやすいよう「Daily 2026/09/28」の形にする。
        return "Daily " + self.notion_date(record).replace("-", "/")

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
        rows = [f"# Daily / {record['spec']['experiment_id']}", ""]
        if "planning" in summary:
            rows += self.nightly_rows(summary)
        else:
            rows += ["## 研究記録の状況"]
            rows += ["- " + line(item) for item in summary["observations"]] or [
                "新しい記録はありません。"
            ]
            rows.append("")
        # AI考察を行っていない日は、未実施の定型文を並べない。
        # 古い記録はanalysis_performedを持たないため、既定の未実施文かどうかで判断する。
        performed = summary.get("analysis_performed")
        if performed is None:
            performed = summary["findings"] != ["AIによる考察は未実施です。"]
        if performed:
            for title, key in (
                ("AIによる考察", "findings"),
                ("次の候補", "next_actions"),
                ("注意点", "limitations"),
            ):
                rows += ["## " + title, *["- " + line(item) for item in summary[key]], ""]
        return "\n".join(rows).rstrip() + "\n"

    @staticmethod
    def nightly_rows(summary):
        """夜間ジョブのDaily。昨夜の作業内容と、実験後に確認した実行状態を分けて書く。"""
        planning = summary["planning"]
        status = planning.get("status")
        title = "## 昨夜の作業"
        if status:
            title += "（" + JOB_STATUS.get(status, status)
            if status != "COMPLETED" and planning.get("detail"):
                title += "：" + line(planning["detail"])
            title += "）"
        # どんなTaskだったかは、本人が登録したTaskの目的の文で示す。
        rows = [title, readable(planning.get("objective") or f"Task {planning['task_id']}")]
        brief = planning["brief"]
        if brief:
            rows += [
                "",
                "### やったこと（Codexの報告）",
                *["- " + readable(item) for item in brief["findings"]],
                "",
                "### 未確認のこと・注意点",
                *["- " + readable(item) for item in brief["limitations"]],
            ]
        else:
            rows += ["", "Codexの作業報告は保存されていません。"]
        rows += ["", "## 実験の実行状態・結果"]
        rows += ["- " + line(item) for item in summary["execution_observations"]]
        return rows + [""]
