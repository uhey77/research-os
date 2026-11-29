"""待機中の夜間ジョブを取得し、試行トークンとleaseを発行する。"""

from uuid import uuid4

from research_os.domain.services.nightly_job_claim import claim_nightly_job


class ClaimNightlyJob:
    def __init__(self, uow, queries, clock):
        self.uow = uow
        self.queries = queries
        self.clock = clock

    def execute(self, job_id, *, cloud_reserved=False):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(job_id)
            claim_nightly_job(
                job,
                bridge_entries=uow.cloud_bridge.find_unsettled_or_job(job_id),
                cloud_reserved=cloud_reserved,
                jobs=uow.nightly_jobs,
                now=self.clock(),
                token=uuid4().hex,
            )
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
