"""時刻の実装。"""

from datetime import UTC, datetime

from research_os.domain.models.clock import IClock


class SystemClock(IClock):
    def __call__(self):
        return datetime.now(UTC).timestamp()


class CallableClock(IClock):
    """時刻を返す関数を IClock として使う（テストで時刻を固定するときなど）。"""

    def __init__(self, function):
        self.function = function

    def __call__(self):
        return self.function()
