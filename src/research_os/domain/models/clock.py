"""時刻の共通定義。研究運用の日付（夜間枠・Daily・予算）はJSTで数える。"""

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")


def now():
    return datetime.now(UTC).isoformat()


class IClock(ABC):
    """現在時刻（UNIX秒）。lease・期限・開始時刻の判定に使う。"""

    @abstractmethod
    def __call__(self) -> float: ...
