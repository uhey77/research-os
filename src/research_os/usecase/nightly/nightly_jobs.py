"""夜間ジョブのユースケースをまとめた窓口。返り値は従来の台帳と同じ辞書の形。

段階3で Injector から各ユースケースを直接受け取る形にしたら、この窓口は消す。
"""

from research_os.infrastructures.clock import CallableClock, SystemClock
from research_os.infrastructures.sqlite.nightly_job_repository import (
    SqliteNightlyJobQueryRepository,
)
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWorkFactory
from research_os.usecase.nightly.advance_nightly_job import AdvanceNightlyJob
from research_os.usecase.nightly.cancel_nightly_job import CancelNightlyJob
from research_os.usecase.nightly.claim_nightly_job import ClaimNightlyJob
from research_os.usecase.nightly.heartbeat_nightly_job import HeartbeatNightlyJob
from research_os.usecase.nightly.quarantine_nightly_job import QuarantineNightlyJob
from research_os.usecase.nightly.recover_nightly_jobs import RecoverNightlyJobs
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob
from research_os.usecase.nightly.resolve_nightly_job import ResolveNightlyJob
from research_os.usecase.nightly.revise_nightly_job import ReviseNightlyJob
from research_os.usecase.nightly.save_nightly_report import SaveNightlyReport


class NightlyJobs:
    def __init__(self, store, *, clock=None):
        clock = CallableClock(clock) if clock else SystemClock()
        uow = SqliteUnitOfWorkFactory(store)
        self.queries = SqliteNightlyJobQueryRepository(store)
        self._register = RegisterNightlyJob(uow, self.queries)
        self._revise = ReviseNightlyJob(uow, self.queries)
        self._claim = ClaimNightlyJob(uow, self.queries, clock)
        self._advance = AdvanceNightlyJob(uow, self.queries, clock)
        self._heartbeat = HeartbeatNightlyJob(uow, clock)
        self._cancel = CancelNightlyJob(uow, self.queries)
        self._recover = RecoverNightlyJobs(uow, self.queries, clock)
        self._quarantine = QuarantineNightlyJob(uow)
        self._resolve = ResolveNightlyJob(uow, self.queries)
        self._save_report = SaveNightlyReport(uow, self.queries)

    def list(self):
        return [job.to_dict() for job in self.queries.find_all()]

    def get(self, job_id):
        return self.queries.find_by_id(job_id).to_dict()

    def register(self, path):
        return self._register.execute(path).to_dict()

    def revise(self, path):
        return self._revise.execute(path).to_dict()

    def claim(self, job_id, *, cloud_reserved=False):
        return self._claim.execute(job_id, cloud_reserved=cloud_reserved).to_dict()

    def update(self, job_id, token, status, detail, result=None):
        return self._advance.execute(job_id, token, status, detail, result).to_dict()

    def heartbeat(self, job_id, token):
        self._heartbeat.execute(job_id, token)

    def cancel(self, job_id):
        return self._cancel.execute(job_id).to_dict()

    def recover(self):
        return [job.to_dict() for job in self._recover.execute()]

    def quarantine(self, job_id):
        self._quarantine.execute(job_id)

    def resolve(self, job_id, note):
        return self._resolve.execute(job_id, note).to_dict()

    def save_report(self, job_id, expected_status, daily_result):
        return self._save_report.execute(job_id, expected_status, daily_result).to_dict()
