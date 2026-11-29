"""Deterministic reports: facts, provenance and explicit gaps."""

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.kinds import DailyKind, ResultKind, line
from research_os.research import KINDS as STUDY_KINDS

# summary.kind の値→記録種別。kindを持たない記録は正規化した取り込み結果として扱う。
KINDS = {"daily": DailyKind(), **STUDY_KINDS}
RESULT = ResultKind()


def kind_for(record):
    name = record["summary"].get("kind")
    if name is None:
        return RESULT
    if name not in KINDS:
        raise ResearchError(f"未対応の記録種別です: {name}")
    return KINDS[name]


def render_report(record):
    return kind_for(record).report(record)


def supports_sync(record):
    return kind_for(record).syncable(record)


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
        kind = kind_for(record)
        rows += [
            f"- {line(spec['project_id'])}/{line(spec['experiment_id'])} rev {spec['revision']}: "
            f"{summary['validation_status']} / {kind.context_value(record)}",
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
        rows += kind.context_details(record)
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
