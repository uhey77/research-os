from injector import inject

from research_os.domain.models.clock import IClock
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class HeartbeatNightlyJob:
    """実行中の試行のleaseを延ばす。所有権を失っていれば止める。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, clock: IClock):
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
