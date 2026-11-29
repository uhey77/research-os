"""leaseが切れた試行を要確認（UNKNOWN）にする。自動では再実行しない。"""

from research_os.domain.models.nightly_job.status import JobStatus


class RecoverNightlyJobs:
    def __init__(self, uow, queries, clock):
        self.uow = uow
        self.queries = queries
        self.clock = clock

    def execute(self):
        with self.uow() as uow:
            now = self.clock()
            for job in uow.nightly_jobs.find_by_statuses(
                frozenset({JobStatus.CLAIMED, JobStatus.RUNNING})
            ):
                if job.lease_expired(now):
                    job.expire_lease()
                    uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_all()
