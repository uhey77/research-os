"""隔離実行の試行（execution_attempts）の集約。1つの固定仕様を1回だけ実行する。"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, PrivateAttr

from research_os.domain.models.errors import ResearchError


class ExecutionStatus(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    COLLECTING = "COLLECTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


# 未完了・未照合。この状態の試行がある間は次の実行を始めない。
UNSETTLED = frozenset(
    {
        ExecutionStatus.STARTING,
        ExecutionStatus.RUNNING,
        ExecutionStatus.UNKNOWN,
        ExecutionStatus.COLLECTING,
    }
)

# 実行中。終了時刻をまだ持たない。
IN_PROGRESS = frozenset({ExecutionStatus.STARTING, ExecutionStatus.RUNNING})

RESTORED_DETAIL = "バックアップから復元。元プロセスの停止・照合が必要"


class ExecutionAttempt(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    attempt_id: str
    spec_hash: str
    # 仕様全体で1回の試行。条件ごとの結果は記録（execution_events）に残す。
    run_key: str = "*"
    status: ExecutionStatus
    started_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    detail: str = ""

    _events: list[tuple[str, str]] = PrivateAttr(default_factory=list)

    @classmethod
    def start(cls, *, attempt_id, spec_hash, now, has_unsettled, has_same_spec):
        if has_unsettled:
            raise ResearchError("未完了または未照合の実行があります")
        if has_same_spec:
            raise ResearchError("同じ仕様の再投入はできません。新しい承認対象が必要です")
        return cls(
            attempt_id=attempt_id,
            spec_hash=spec_hash,
            status=ExecutionStatus.STARTING,
            started_at=now,
        )

    def pull_events(self):
        events, self._events = self._events, []
        return events

    def record(self, *, status, detail, exit_code, now):
        """状態を記録する。終わった状態なら終了時刻を付ける。"""
        self.status = status
        self.detail = detail
        self.exit_code = exit_code
        self.finished_at = None if self.status in IN_PROGRESS else now
        self._events.append((str(self.status), detail))

    def to_dict(self):
        return {
            "attempt_id": self.attempt_id,
            "spec_hash": self.spec_hash,
            "run_key": self.run_key,
            "status": str(self.status),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "detail": self.detail,
        }
