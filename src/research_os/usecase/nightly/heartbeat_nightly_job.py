"""実行中の試行のleaseを延ばす。所有権を失っていれば止める。"""

from research_os.domain.models.errors import ResearchError


class HeartbeatNightlyJob:
    def __init__(self, uow, clock):
        self.uow = uow
        self.clock = clock

    def execute(self, job_id, token):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id_or_none(job_id)
            if job is None:
                raise ResearchError("試行の所有権を失いました")
            job.heartbeat(token=token, now=self.clock())
            uow.nightly_jobs.update(job)
            uow.commit()
