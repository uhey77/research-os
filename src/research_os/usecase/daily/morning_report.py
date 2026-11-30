"""Slack Dailyの朝の報告の本文。"""

import re
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path

from research_os.domain.models.nightly_job.status import STATUS_LABELS
from research_os.domain.models.text import shorten

# 期限（06:00）後も夜間ジョブが終わっていなければ、この時刻まで待ってから状態だけ報告する。
MORNING_GIVE_UP = clock_time(12, 0)


def morning_text(day, job, notion_url=None, *, pull=None, pr_error=None):
    date = datetime.fromisoformat(day)
    lines = [f"☀️ **朝の報告（{date:%m/%d}）**", ""]
    if job is None:
        lines.append("昨夜は登録されたTaskがありませんでした。")
    else:
        spec, result = job["spec"], job["result"]
        brief = result.get("brief") or {}
        analysis = result.get("analysis") or {}
        lines.append(
            f"- **昨夜のTask**：{spec['task_id']} rev {spec['task_revision']}"
            f"（{STATUS_LABELS.get(job['status'], job['status'])}）"
        )
        lines.append(f"- **目的**：{shorten(spec.get('objective', ''), 240)}")
        if job["status"] != "COMPLETED":
            lines.append(f"- **状態**：{job['detail']}")
        sections = (
            ("やったこと", brief.get("findings")),
            ("検証", result.get("tests")),
            ("未完了・注意点", brief.get("limitations")),
            ("次の候補", brief.get("next_actions")),
            ("実験結果から分かったこと", analysis.get("findings")),
            ("実験結果の限界", analysis.get("limitations")),
        )
        for title, items in sections:
            if items:
                lines += ["", f"**{title}**", ""]
                lines.extend(f"- {shorten(item, 400)}" for item in items[:8])
        files = changed_files(result.get("directory"))
        lines += ["", "**成果物**", ""]
        if files:
            shown = "、".join(files[:8]) + (f" ほか{len(files) - 8}件" if len(files) > 8 else "")
            if pull:
                lines.append(f"- **変更ファイル**：{shown}")
                lines.append(f"- **PR**：{pull['url']}（`{pull['branch']}`）")
            else:
                lines.append(f"- **変更ファイル（PR未作成）**：{shown}")
                lines.append(f"- **差分**：`{Path(result['directory']) / 'changes.patch'}`")
                if pr_error:
                    lines.append(f"- **PR**：作成できませんでした（{shorten(pr_error, 200)}）")
        experiments = result.get("experiments") or []
        lines.append(f"- **実験**：{len(experiments)}件" if experiments else "- **実験**：なし")
    if notion_url:
        lines.append(f"- **Notion**：{notion_url}")
    if pull:
        lines.append(
            "\n---\n\nまずPRと添付の実装レポートを確認し、取り込むなら「マージ」と返信してください。"
            "マージすると、今夜はその変更の上で実装します。\n"
            "今日のTaskもこのスレッドで決めましょう。返信すると一緒に考えます。"
            "内容が固まったら「登録」で今夜の枠に登録します。"
        )
    else:
        lines.append(
            "\n---\n\n今日のTaskをこのスレッドで決めましょう。返信すると一緒に考えます。"
            "内容が固まったら「登録」で今夜の枠に登録します。"
        )
    return "\n".join(lines)


def changed_files(directory):
    if not directory:
        return []
    patch = Path(directory) / "changes.patch"
    if not patch.is_file() or patch.stat().st_size > 64 * 1024 * 1024:
        return []
    files = []
    with patch.open("rb") as stream:
        for line in stream:
            match = re.match(rb"diff --git a/(.+) b/(.+)$", line.rstrip(b"\n"))
            if match:
                files.append(match.group(2).decode(errors="replace"))
    return files


def local_note(result):
    """手元のmainの同期結果を、Slackで本人に伝える1行にする。"""
    if result is None:
        return ""
    if result["state"] == "updated":
        return f"手元の研究リポジトリのmainも {result['local'][:10]} へ更新しました。"
    if result["state"] == "current":
        return "手元の研究リポジトリのmainは最新です。"
    return (
        f"⚠️ 手元のmainは更新していません（{result['detail']}）。必要なら `git pull` してください。"
    )
