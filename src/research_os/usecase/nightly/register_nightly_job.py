from pathlib import Path

from injector import inject

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.job import NightlyJob
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.nightly_job.spec import validate
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import parse_json


class RegisterNightlyJob:
    """夜間ジョブを登録する。同じ夜間枠に同じ仕様があれば、何もしない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: INightlyJobQueryRepository):
        self.uow = uow
        self.queries = queries

    def execute(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        with self.uow() as uow:
            existing = uow.nightly_jobs.find_by_id_or_slot(
                spec["job_id"], spec["project_id"], spec["scheduled_date"], spec["kind"]
            )
            if existing:
                if existing.spec != spec:
                    raise ResearchError(
                        "同じ夜間枠は登録済みです。待機中の訂正はreviseを使ってください"
                    )
            else:
                uow.nightly_jobs.create(NightlyJob.register(spec))
            uow.commit()
        return self.queries.find_by_id(spec["job_id"])
