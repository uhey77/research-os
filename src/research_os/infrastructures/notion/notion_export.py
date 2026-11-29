"""Verified, local-only page preparation for the connected Notion MCP workflow."""

import re
from uuid import UUID

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.reports import kind_for, render_report, supports_sync
from research_os.infrastructures.sqlite.outbox import Outbox


def notion_report_text(record):
    """Notionへ載せる自動レポート本文。

    ページのタイトルと重なる先頭の見出しと本人欄を除き、ローカルリンクは名前だけ残す。
    """
    report = render_report(record).split("## 本人の考察・判断", 1)[0]
    if report.startswith("# "):
        report = report.split("\n", 1)[1] if "\n" in report else ""
    # Local relative links would be broken on Notion; retain their labels only.
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（出典はローカル保存）", report)


def _notion_report(record):
    """Convert our deterministic report tables; never attach local evidence files."""
    lines = notion_report_text(record).splitlines()
    output = []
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
            output.append(line)
    if in_table:
        output.append("</table>")
    return "\n".join(output).strip()


def notion_page_url(page_id):
    return "https://www.notion.so/" + UUID(page_id).hex


def export_notion(store, project_id, experiment_id, destination, data_source_id, research_page_id):
    """Enqueue and export the latest import. Does not claim or send a delivery."""
    try:
        data_source_id = str(UUID(data_source_id))
        research_page_id = str(UUID(research_page_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ResearchError("Notionのdata source ID・研究ページIDはUUIDで指定してください") from exc
    if not re.fullmatch(r"notion:[A-Za-z0-9_-]{1,64}", destination):
        raise ResearchError("Notionの配送先を指定してください")
    record = store.latest(project_id, experiment_id)
    if record is None:
        raise ResearchError("指定した取り込み記録がありません")
    store.verify(record)
    if not supports_sync(record):
        raise ResearchError("この記録形式の自動同期には対応していません")
    body = _notion_report(record)
    binding = canonical(
        {
            "service": "notion",
            "data_source_id": data_source_id,
            "research_page_id": research_page_id,
        }
    )
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT config_json FROM destination_bindings WHERE destination=?", (destination,)
        ).fetchone()
        if existing and existing[0] != binding:
            raise ResearchError("配送先の別名は別のdata source・研究ページに登録済みです")
        db.execute(
            "INSERT OR IGNORE INTO destination_bindings VALUES (?,?)", (destination, binding)
        )
        db.commit()
    item = Outbox(store).enqueue(project_id, experiment_id, destination)
    if item["snapshot_hash"] != record["snapshot_hash"]:
        raise ResearchError("準備中に新しい結果が登録されました。再度出力してください")
    fields = kind_for(record).notion_fields(record)
    executed = record.get("execution") is not None
    planned, valid = fields["planned"], fields["valid"]
    # Research KnowledgeDBの見える項目だけを使う。照合用の値は本文に書く。
    properties = {
        "Title": (
            "【接続テスト・架空データ】Research Agent同期検証"
            if project_id == "research-os-selftest"
            else fields["title"]
        ),
        # Dailyも研究ページの「実験」ビューに並べる。
        "Explanation": "実験",
        "Research": canonical([notion_page_url(research_page_id)]),
        "date:日付:start": kind_for(record).notion_date(record),
        "date:日付:is_datetime": 0,
    }
    content = body + "\n\n"
    if kind_for(record).notion_provenance:
        content += (
            f"検査済み条件：{valid}/{planned}"
            + (
                "（コマンド終了後の出力検査）。\n"
                if executed
                else "（Research OSによる実験の実行完了件数ではありません）。\n"
            )
            + f"元データのハッシュ：{record['snapshot_hash']}\n\n"
        )
    # 区切り線より下は本人が自由に書く欄。自動更新では触れない。
    content += "---\n"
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
