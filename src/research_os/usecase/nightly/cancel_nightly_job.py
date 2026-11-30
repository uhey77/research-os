"""夜間ジョブの取消を要求する。"""

from injector import inject

from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class CancelNightlyJob:
    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: INightlyJobQueryRepository):
        self.uow = uow
        self.queries = queries

    def execute(self, job_id):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(job_id)
            job.request_cancel()
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
