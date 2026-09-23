"""Verified, local-only page preparation for the connected Notion MCP workflow."""

import re
from uuid import UUID

from .outbox import Outbox
from .reports import kind_for, render_report, supports_sync
from .validation import ResearchError, canonical, digest


def notion_report_text(record):
    """Notionへ載せる自動レポート本文。本人欄を除き、ローカルリンクは名前だけ残す。"""
    report = render_report(record).split("## 本人の考察・判断", 1)[0]
    # Local relative links would be broken on Notion; retain their labels only.
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（出典はローカル保存）", report)


def _notion_report(record):
    """Convert our deterministic report tables; never attach local evidence files."""
    lines = notion_report_text(record).splitlines()[1:]
    output = ["## 自動レポート"]
    in_table = False
    for line in lines:
        if line.startswith("|"):
            cells = re.split(r"(?<!\\)\|", line.strip("|"))
            if all(re.fullmatch(r"\s*:?-+:?\s*", cell) for cell in cells):
                continue
            if not in_table:
                output.append('<table header-row="true">')
                in_table = True
            output.append("\t<tr>")
            output.extend(
                "\t\t<td>" + cell.strip().replace("<", "\\<").replace(">", "\\>") + "</td>"
                for cell in cells
            )
            output.append("\t</tr>")
        else:
            if in_table:
                output.append("</table>")
                in_table = False
            output.append("#" + line if line.startswith("## ") else line)
    if in_table:
        output.append("</table>")
    return "\n".join(output).strip()


def export_notion(store, project_id, experiment_id, destination, data_source_id):
    """Enqueue and export the latest import. Does not claim or send a delivery."""
    try:
        data_source_id = str(UUID(data_source_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ResearchError("Notionのdata source IDはUUIDで指定してください") from exc
    if not re.fullmatch(r"notion:[A-Za-z0-9_-]{1,64}", destination):
        raise ResearchError("Notionの配送先を指定してください")
    record = store.latest(project_id, experiment_id)
    if record is None:
        raise ResearchError("指定した取り込み記録がありません")
    store.verify(record)
    if not supports_sync(record):
        raise ResearchError("この記録形式の自動同期には対応していません")
    body = _notion_report(record)
    binding = canonical({"service": "notion", "data_source_id": data_source_id})
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT config_json FROM destination_bindings WHERE destination=?", (destination,)
        ).fetchone()
        if existing and existing[0] != binding:
            raise ResearchError("配送先の別名は別のdata sourceに登録済みです")
        db.execute(
            "INSERT OR IGNORE INTO destination_bindings VALUES (?,?)", (destination, binding)
        )
        db.commit()
    item = Outbox(store).enqueue(project_id, experiment_id, destination)
    if item["snapshot_hash"] != record["snapshot_hash"]:
        raise ResearchError("準備中に新しい結果が登録されました。再度出力してください")
    spec, summary = record["spec"], record["summary"]
    fields = kind_for(record).notion_fields(record)
    executed = record.get("execution") is not None
    planned, valid = fields["planned"], fields["valid"]
    properties = {
        "Name": (
            "【接続テスト・架空データ】Research Agent同期検証"
            if project_id == "research-os-selftest"
            else fields["title"]
        ),
        "Project ID": project_id,
        "Experiment ID": experiment_id,
        "Revision": spec["revision"],
        "Record Type": fields["record_type"],
        "Execution Status": "完了" if executed else "未確認",
        "Validation Status": "適合" if summary["validation_status"] == "VALID" else "不適合",
        # Validation of historical conditions is not evidence of successful executions.
        "Planned Runs": planned,
        "Completed Runs": planned if executed else None,
        "Metric Name": spec["evaluation"]["metric"],
        "Unit": spec["evaluation"]["unit"],
        "Metric Value": fields["metric_value"],
        "Comparison Group": fields["comparison_group"],
        "date:Last Observed:start": record["imported_at"],
        "date:Last Observed:is_datetime": 1,
        "Analysis Status": "完了" if fields["analysis_done"] else "未実施",
        "Review Status": "未確認",
        "Snapshot Hash": record["snapshot_hash"],
        "Last Event ID": item["event_id"],
    }
    content = (
        body
        + f"\n\n配送イベントID：{item['event_id']}\n"
        + f"検査済み条件：{valid}/{planned}"
        + (
            "（コマンド終了後の出力検査）。\n\n"
            if executed
            else "（Research OSによる実験の実行完了件数ではありません）。\n\n"
        )
        + "## 本人メモ\nここは本人の考察・判断を記入する欄です。自動更新の対象外です。"
    )
    request = {
        "parent": {"data_source_id": data_source_id},
        "pages": [{"properties": properties, "content": content}],
    }
    return {
        "event_id": item["event_id"],
        "status": item["status"],
        "existing_page_id": item["target_external_id"],
        "request_hash": digest(canonical(request).encode()),
        "request": request,
        "transport": "ローカル送信データ。配送は別の同期処理が担当",
    }
