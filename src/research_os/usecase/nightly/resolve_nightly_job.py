"""要確認（UNKNOWN）のジョブを、本人が照合した根拠つきで失敗として閉じる。"""

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.job import require_resolution_note


class ResolveNightlyJob:
    def __init__(self, uow, queries):
        self.uow = uow
        self.queries = queries

    def execute(self, job_id, note):
        require_resolution_note(note)
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id_or_none(job_id)
            if job is None:
                raise ResearchError("UNKNOWNのジョブだけ照合できます")
            job.resolve(note)
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
