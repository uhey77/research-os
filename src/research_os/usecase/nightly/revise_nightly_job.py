from pathlib import Path

from injector import inject

from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.nightly_job.spec import validate
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import parse_json


class ReviseNightlyJob:
    """待機中の夜間ジョブの仕様を、Taskのrevisionを上げて訂正する。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: INightlyJobQueryRepository):
        self.uow = uow
        self.queries = queries

    def execute(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(spec["job_id"])
            job.revise(spec)
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(spec["job_id"])
