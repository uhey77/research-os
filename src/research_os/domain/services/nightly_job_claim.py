"""夜間ジョブの取得可否。ジョブ自身の状態に加え、接続台帳とほかのジョブを見て決める。"""

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.status import ACTIVE


def claim_nightly_job(job, *, bridge_entries, cloud_reserved, jobs, now, token):
    """クラウド管理・未照合の接続があれば取得しない。クラウドが予約した当該ジョブだけは例外。"""
    reserved_for_this_job = (
        cloud_reserved
        and len(bridge_entries) == 1
        and bridge_entries[0].job_id == job.job_id
        and bridge_entries[0].phase == "RESERVED"
    )
    if bridge_entries and not reserved_for_this_job:
        raise ResearchError(
            "クラウド管理ジョブまたは未照合の接続があります。nightly cloud-runを使用してください"
        )
    job.claim(now=now, token=token, others_active=jobs.exists_with_status(ACTIVE))
