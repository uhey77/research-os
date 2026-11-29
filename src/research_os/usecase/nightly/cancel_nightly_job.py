"""夜間ジョブの取消を要求する。"""


class CancelNightlyJob:
    def __init__(self, uow, queries):
        self.uow = uow
        self.queries = queries

    def execute(self, job_id):
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id(job_id)
            job.request_cancel()
            uow.nightly_jobs.update(job)
            uow.commit()
        return self.queries.find_by_id(job_id)
