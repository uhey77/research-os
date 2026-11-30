"""試行トークンを持つランナーが、夜間ジョブの状態を進める。"""

from injector import inject

from research_os.domain.models.clock import IClock
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class AdvanceNightlyJob:
    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: INightlyJobQueryRepository, clock: IClock):
        self.uow = uow
        self.queries = queries
        self.clock = clock

    def execute(self, job_id, token, status, detail, result=None):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(job_id)
            job.advance(token=token, status=status, detail=detail, result=result, now=self.clock())
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
