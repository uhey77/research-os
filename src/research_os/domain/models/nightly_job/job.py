from typing import Any

from pydantic import BaseModel, ConfigDict, PrivateAttr

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.spec import timestamp
from research_os.domain.models.nightly_job.status import REPORTABLE, TRANSITIONS, JobStatus
from research_os.domain.models.validation import canonical

# 試行の所有権（lease）の長さ。ランナーはこれより短い間隔でheartbeatを送る。
LEASE_SECONDS = 60

RESTORED_DETAIL = "バックアップ復元。元のMac・Codex・実験を照合してください"


def require_resolution_note(note):
    if not isinstance(note, str) or not note.strip():
        raise ResearchError("旧Codex・子プロセス・Dockerの停止と成果物の照合根拠が必要です")


class NightlyJob(BaseModel):
    """夜間ジョブの集約。期限切れの所有権（lease）では、別の実行を許可しない。"""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    job_id: str
    project_id: str
    scheduled_date: str
    kind: str
    status: JobStatus
    attempt_token: str | None = None
    lease_until: float | None = None
    cancel_requested: bool = False
    detail: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    spec: dict[str, Any]
    result: dict[str, Any] = {}

    # 状態の変化ごとに nightly_events へ残す記録（状態, 詳細）。リポジトリが保存時に書き出す。
    _events: list[tuple[str, str]] = PrivateAttr(default_factory=list)

    @classmethod
    def register(cls, spec):
        job = cls(
            job_id=spec["job_id"],
            project_id=spec["project_id"],
            scheduled_date=spec["scheduled_date"],
            kind=spec["kind"],
            status=JobStatus.PENDING,
            spec=spec,
        )
        job._record(JobStatus.PENDING, canonical(spec))
        return job

    def pull_events(self):
        events, self._events = self._events, []
        return events

    def _record(self, status, detail):
        self._events.append((str(status), detail))

    def revise(self, spec):
        previous = self.spec
        if (
            self.status != JobStatus.PENDING
            or any(
                spec[k] != previous[k]
                for k in ("project_id", "scheduled_date", "kind", "task_id", "repository")
            )
            or spec["task_revision"] <= previous["task_revision"]
        ):
            raise ResearchError(
                "待機中の同じTaskのみ、revisionを増やして訂正できます。実行中は取消して照合してください"
            )
        self.spec = spec
        self._record(JobStatus.PENDING, canonical(spec))

    def claim(self, *, now, token, others_active):
        """待機中のジョブを取得する。開始前に期限を過ぎていれば保留にする。"""
        if self.status != JobStatus.PENDING:
            raise ResearchError("待機中のジョブだけ取得できます。自動再実行はしません")
        if now < timestamp(self.spec["not_before"]):
            raise ResearchError("開始日時より前です")
        if now >= timestamp(self.spec["deadline"]):
            self.status = JobStatus.HELD
            self.detail = "開始前に期限超過"
            self._record(JobStatus.HELD, "開始前に期限超過")
            return
        if others_active:
            raise ResearchError("実行中・報告待ち・未照合の夜間ジョブがあります")
        self.status = JobStatus.CLAIMED
        self.attempt_token = token
        self.lease_until = now + LEASE_SECONDS
        self._record(JobStatus.CLAIMED, "ローカルランナーが取得")

    def advance(self, *, token, status, detail, result, now):
        """試行トークンを持つランナーが状態を進める。"""
        if (
            not token
            or token != self.attempt_token
            or status not in TRANSITIONS.get(self.status, frozenset())
        ):
            raise ResearchError("古い試行トークンまたは不正な状態遷移です")
        if self.cancel_requested and status in {
            JobStatus.RUNNING,
            JobStatus.REPORT_PENDING,
            JobStatus.COMPLETED,
        }:
            raise ResearchError("取消要求済みです")
        self.status = status
        self.detail = detail
        if result is not None:
            self.result = result
        running = self.status in {JobStatus.CLAIMED, JobStatus.RUNNING}
        self.lease_until = now + LEASE_SECONDS if running else None
        self._record(status, detail)

    def heartbeat(self, *, token, now):
        if (
            token is None
            or token != self.attempt_token
            or self.status not in {JobStatus.CLAIMED, JobStatus.RUNNING}
        ):
            raise ResearchError("試行の所有権を失いました")
        self.lease_until = now + LEASE_SECONDS

    def request_cancel(self):
        """取消を要求する。稼働中なら、停止の確認はランナーが行う。"""
        if self.status in {JobStatus.PENDING, JobStatus.HELD, JobStatus.REPORT_PENDING}:
            self.status = JobStatus.CANCELLED
        self.cancel_requested = True
        self._record(self.status, "取消要求。稼働中の停止確認はランナーが行う")

    def lease_expired(self, now):
        return (
            self.status in {JobStatus.CLAIMED, JobStatus.RUNNING}
            and self.lease_until is not None
            and self.lease_until <= now
        )

    def expire_lease(self):
        self.status = JobStatus.UNKNOWN
        self.detail = "lease失効。旧プロセスと実験を照合するまで再実行禁止"
        self._record(JobStatus.UNKNOWN, "lease失効")

    def quarantine_interrupted(self):
        """クラウド接続が途中で切れたジョブを要確認にする。終わったジョブは変えない。"""
        if self.status not in {
            JobStatus.PENDING,
            JobStatus.CLAIMED,
            JobStatus.RUNNING,
            JobStatus.REPORT_PENDING,
        }:
            return False
        self.status = JobStatus.UNKNOWN
        self.detail = "クラウド接続中断。元のプロセスと両台帳を照合してください"
        return True

    def resolve(self, note):
        """UNKNOWNのジョブを、本人が照合した根拠つきで失敗として閉じる。"""
        if self.status != JobStatus.UNKNOWN:
            raise ResearchError("UNKNOWNのジョブだけ照合できます")
        self.status = JobStatus.FAILED
        self.detail = note
        self._record(JobStatus.FAILED, note)

    def attach_daily(self, *, expected_status, daily_result):
        if self.status != expected_status or expected_status not in REPORTABLE:
            raise ResearchError("報告中にジョブの状態が変わりました")
        self.result = {**self.result, "daily": daily_result}

    def to_dict(self):
        """CLI・Daily・テストが使う辞書の形（列の順も従来の台帳と同じ）。"""
        return {
            "job_id": self.job_id,
            "project_id": self.project_id,
            "scheduled_date": self.scheduled_date,
            "kind": self.kind,
            "status": str(self.status),
            "attempt_token": self.attempt_token,
            "lease_until": self.lease_until,
            "cancel_requested": self.cancel_requested,
            "detail": self.detail,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "spec": self.spec,
            "result": self.result,
        }
