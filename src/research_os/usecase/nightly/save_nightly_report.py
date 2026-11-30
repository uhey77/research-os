"""終わった夜間ジョブに、作成したDailyの結果を記録する。"""

from injector import inject

from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class SaveNightlyReport:
    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: INightlyJobQueryRepository):
        self.uow = uow
        self.queries = queries

    def execute(self, job_id, expected_status, daily_result):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(job_id)
            job.attach_daily(expected_status=expected_status, daily_result=daily_result)
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
