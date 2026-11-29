"""時刻の共通定義。研究運用の日付（夜間枠・Daily・予算）はJSTで数える。"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")


def now():
    return datetime.now(UTC).isoformat()
