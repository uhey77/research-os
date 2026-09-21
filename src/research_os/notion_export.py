"""Verified, local-only page preparation for the connected Notion MCP workflow."""

import re
from uuid import UUID

from .outbox import Outbox
from .reports import render_report
from .validation import ResearchError, canonical, digest


def _notion_report(record):
    """Convert our deterministic report tables; never attach local evidence files."""
    report = render_report(record).split("## 本人の考察・判断", 1)[0]
    # Local relative links would be broken on Notion; retain their labels only.
    report = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（出典はローカル保存）", report)
    lines = report.splitlines()[1:]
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
    records = [
        r
        for r in store.records()
        if r["spec"]["project_id"] == project_id and r["spec"]["experiment_id"] == experiment_id
    ]
    if not records:
        raise ResearchError("指定した取り込み記録がありません")
    record = max(records, key=lambda r: r["spec"]["revision"])
    store.verify(record)
    # The current formatter has a bounded, reviewed DCLG report template.
    if record["summary"].get("kind") != "dclg-unit-comparison":
        raise ResearchError("現在のNotion出力はDCLG比較形式のみ対応しています")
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
    properties = {
        "Name": (
            "【接続テスト・架空データ】Research Agent同期検証"
            if project_id == "research-os-selftest"
            else "DCLG：ベクトル長をそろえた条件と従来条件の比較"
        ),
        "Project ID": project_id,
        "Experiment ID": experiment_id,
        "Revision": spec["revision"],
        "Record Type": "過去結果の取り込み",
        "Execution Status": "未確認",
        "Validation Status": "適合" if summary["validation_status"] == "VALID" else "不適合",
        # Validation of historical conditions is not evidence of successful executions.
        "Planned Runs": summary["planned_conditions"],
        "Completed Runs": None,
        "Metric Name": spec["evaluation"]["metric"],
        "Unit": spec["evaluation"]["unit"],
        "Metric Value": None,
        "Comparison Group": "モデル・正規化条件ごとに分離。4条件の平均なし",
        "date:Last Observed:start": record["imported_at"],
        "date:Last Observed:is_datetime": 1,
        "Analysis Status": "未実施",
        "Review Status": "未確認",
        "Snapshot Hash": record["snapshot_hash"],
        "Last Event ID": item["event_id"],
    }
    content = (
        body
        + f"\n\n配送イベントID：{item['event_id']}\n"
        + f"検査済み条件：{summary['validated_conditions']}/{summary['planned_conditions']}"
        + "（Research OSによる実験の実行完了件数ではありません）。\n\n"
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
        "transport": "Notion MCPによる対話中の配送。自動送信はしない",
    }
