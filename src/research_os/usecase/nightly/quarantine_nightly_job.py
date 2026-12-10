from injector import inject

from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class QuarantineNightlyJob:
    """クラウド接続が途中で切れたジョブを要確認にする。プロセスは再起動しない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory):
        self.uow = uow

    def execute(self, job_id):
        # 手元で登録しただけのジョブも、nightly run から実行させない
        with self.uow() as uow:
            job = uow.nightly_jobs.find_by_id_or_none(job_id)
            if job is not None and job.quarantine_interrupted():
                uow.nightly_jobs.update(job)
            uow.commit()
