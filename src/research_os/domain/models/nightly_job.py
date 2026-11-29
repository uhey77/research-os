"""夜間ジョブの状態・仕様の検査・日時の扱い。"""

import re
import time
from datetime import date, datetime, timedelta
from datetime import time as time_of_day
from pathlib import Path

from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import identifier


def remaining_timeout(deadline, maximum=30):
    remaining = deadline - time.time()
    if remaining <= 0:
        raise ResearchError("夜間ジョブの期限を超えました")
    return min(maximum, remaining)


ACTIVE = {"CLAIMED", "RUNNING", "REPORT_PENDING", "UNKNOWN"}


# 夜間ジョブの状態の表示名（朝の報告・PR本文）。
STATUS_LABELS = {
    "COMPLETED": "完了",
    "FAILED": "失敗",
    "HELD": "保留（認証・利用枠など）",
    "CANCELLED": "取消",
    "UNKNOWN": "要確認",
    "PENDING": "実行待ち",
    "CLAIMED": "取得済み",
    "RUNNING": "実行中",
    "REPORT_PENDING": "報告待ち",
}


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.timestamp()
    except (TypeError, ValueError, OverflowError) as exc:
        raise ResearchError("日時はタイムゾーン付きISO 8601で指定してください") from exc


def validate(spec):
    fields = {
        "schema_version",
        "job_id",
        "project_id",
        "scheduled_date",
        "kind",
        "task_id",
        "task_revision",
        "objective",
        "rationale",
        "acceptance_criteria",
        "not_before",
        "deadline",
        "weekly",
        "repository",
        "code_commit",
    }
    if (
        not isinstance(spec, dict)
        or set(spec) != fields
        or type(spec["schema_version"]) is not int
        or spec["schema_version"] != 1
    ):
        raise ResearchError("夜間ジョブは定義済みのschema_version 1の全項目が必要です")
    for key in ("job_id", "project_id", "task_id"):
        identifier(spec[key], key)
    if type(spec["task_revision"]) is not int or spec["task_revision"] < 1:
        raise ResearchError("task_revisionは1以上の整数です")
    for key in ("objective", "rationale", "acceptance_criteria"):
        if not isinstance(spec[key], str) or not spec[key].strip() or len(spec[key]) > 12000:
            raise ResearchError(f"{key}は1〜12000文字です")
    if spec["kind"] != "nightly" or type(spec["weekly"]) is not bool:
        raise ResearchError("kindはnightly、weeklyは真偽値です")
    try:
        day = date.fromisoformat(spec["scheduled_date"])
        if day.isoformat() != spec["scheduled_date"]:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ResearchError("scheduled_dateはYYYY-MM-DDです") from exc
    start, end = timestamp(spec["not_before"]), timestamp(spec["deadline"])
    if end <= start or datetime.fromtimestamp(start, JST).date() != day:
        raise ResearchError("予定日は開始日時のJST日付、期限は開始より後にしてください")
    if not isinstance(spec["code_commit"], str) or not re.fullmatch(
        r"[0-9a-f]{40}", spec["code_commit"]
    ):
        raise ResearchError("code_commitは完全なcommit SHAです")
    if not isinstance(spec["repository"], str) or not Path(spec["repository"]).is_absolute():
        raise ResearchError("repositoryは絶対パスです")
    return dict(spec)


def night_window(start, deadline, current=None):
    """次に来る開始時刻（JST）と、その後の最初の期限を返す。"""
    try:
        begin, end = (
            v if isinstance(v, time_of_day) else time_of_day.fromisoformat(v)
            for v in (start, deadline)
        )
    except (TypeError, ValueError) as exc:
        raise ResearchError("開始・期限はHH:MM形式で指定してください") from exc
    current = (current or datetime.now(JST)).astimezone(JST)
    not_before = datetime.combine(current.date(), begin, JST)
    if not_before <= current:
        not_before += timedelta(days=1)
    limit = datetime.combine(not_before.date(), end, JST)
    if limit <= not_before:
        limit += timedelta(days=1)
    return not_before, limit
