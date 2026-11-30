"""Notionのページに載せる自動レポート本文の整形。ローカルの証拠ファイルは載せない。"""

import re
from uuid import UUID

from research_os.domain.services.reports import render_report


def notion_report_text(record):
    """Notionへ載せる自動レポート本文。

    ページのタイトルと重なる先頭の見出しと本人欄を除き、ローカルリンクは名前だけ残す。
    """
    report = render_report(record).split("## 本人の考察・判断", 1)[0]
    if report.startswith("# "):
        report = report.split("\n", 1)[1] if "\n" in report else ""
    # Local relative links would be broken on Notion; retain their labels only.
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（出典はローカル保存）", report)


def notion_report_body(record):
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
