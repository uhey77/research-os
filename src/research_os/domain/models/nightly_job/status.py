"""夜間ジョブの状態と、許される状態遷移。"""

from enum import StrEnum


class JobStatus(StrEnum):
    PENDING = "PENDING"
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    REPORT_PENDING = "REPORT_PENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    HELD = "HELD"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


# 実行中・報告待ち・未照合。この状態のジョブがある間は次のジョブを取得しない。
ACTIVE = frozenset(
    {JobStatus.CLAIMED, JobStatus.RUNNING, JobStatus.REPORT_PENDING, JobStatus.UNKNOWN}
)

# 試行トークンを持つランナーが進められる遷移。取得（CLAIMED）・取消・lease失効・照合は別の操作。
TRANSITIONS = {
    JobStatus.CLAIMED: frozenset(
        {
            JobStatus.RUNNING,
            JobStatus.HELD,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.UNKNOWN,
        }
    ),
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.RUNNING,
            JobStatus.REPORT_PENDING,
            JobStatus.HELD,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.UNKNOWN,
        }
    ),
    JobStatus.REPORT_PENDING: frozenset(
        {JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.UNKNOWN}
    ),
}

# Dailyを作って報告できる、終わった状態。
REPORTABLE = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.HELD, JobStatus.CANCELLED})

# 夜間ジョブの状態の表示名（朝の報告・PR本文）。
STATUS_LABELS = {
    JobStatus.COMPLETED: "完了",
    JobStatus.FAILED: "失敗",
    JobStatus.HELD: "保留（認証・利用枠など）",
    JobStatus.CANCELLED: "取消",
    JobStatus.UNKNOWN: "要確認",
    JobStatus.PENDING: "実行待ち",
    JobStatus.CLAIMED: "取得済み",
    JobStatus.RUNNING: "実行中",
    JobStatus.REPORT_PENDING: "報告待ち",
}
