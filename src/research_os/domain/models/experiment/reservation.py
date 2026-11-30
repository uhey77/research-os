"""自動実験の時間予約（autonomy_reservations）。失敗しても上限分を使ったものとして数える。"""

from pydantic import BaseModel, ConfigDict

from research_os.domain.models.errors import ResearchError

RESERVED = "RESERVED"


class Reservation(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    spec_hash: str
    day: str
    seconds: int
    status: str
    created_at: str

    @classmethod
    def reserve(cls, *, spec_hash, day, seconds, daily_seconds, used, has_open, has_same_spec, now):
        if has_open:
            raise ResearchError("未完了の予約があります。実プロセスを照合してください")
        if used + seconds > daily_seconds:
            raise ResearchError("本日の実験時間上限を超えます")
        if has_same_spec:
            raise ResearchError("同じ実行仕様は予約済みです。自動再試行しません")
        return cls(spec_hash=spec_hash, day=day, seconds=seconds, status=RESERVED, created_at=now)

    def settle(self, status):
        """実行の結果で予約を閉じる。使った時間は戻さない。"""
        self.status = status

    def to_dict(self):
        return self.model_dump()
