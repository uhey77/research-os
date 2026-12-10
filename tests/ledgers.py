from research_os.controllers.container import build_container
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.infrastructures.clock import CallableClock
from research_os.usecase.delivery.acknowledge_webhook import AcknowledgeWebhook
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery
from research_os.usecase.delivery.finish_delivery import FinishDelivery
from research_os.usecase.delivery.recover_deliveries import RecoverDeliveries
from research_os.usecase.delivery.resolve_delivery import ResolveDelivery
from research_os.usecase.delivery.retry_delivery import RetryDelivery
from research_os.usecase.nightly.advance_nightly_job import AdvanceNightlyJob
from research_os.usecase.nightly.cancel_nightly_job import CancelNightlyJob
from research_os.usecase.nightly.claim_nightly_job import ClaimNightlyJob
from research_os.usecase.nightly.heartbeat_nightly_job import HeartbeatNightlyJob
from research_os.usecase.nightly.quarantine_nightly_job import QuarantineNightlyJob
from research_os.usecase.nightly.recover_nightly_jobs import RecoverNightlyJobs
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob
from research_os.usecase.nightly.resolve_nightly_job import ResolveNightlyJob
from research_os.usecase.nightly.revise_nightly_job import ReviseNightlyJob
from research_os.usecase.nightly.save_nightly_report import SaveNightlyReport


class NightlyJobs:
    """テストの準備・確認用。組み立ての場所のユースケースを呼び、従来の辞書の形で返す。"""

    def __init__(self, store, *, clock=None):
        self.container = build_container(store, clock=CallableClock(clock) if clock else None)
        self.queries = self.container.get(INightlyJobQueryRepository)

    def list(self):
        return [job.to_dict() for job in self.queries.find_all()]

    def get(self, job_id):
        return self.queries.find_by_id(job_id).to_dict()

    def register(self, path):
        return self.container.get(RegisterNightlyJob).execute(path).to_dict()

    def revise(self, path):
        return self.container.get(ReviseNightlyJob).execute(path).to_dict()

    def claim(self, job_id, *, cloud_reserved=False):
        return (
            self.container.get(ClaimNightlyJob)
            .execute(job_id, cloud_reserved=cloud_reserved)
            .to_dict()
        )

    def update(self, job_id, token, status, detail, result=None):
        return (
            self.container.get(AdvanceNightlyJob)
            .execute(job_id, token, status, detail, result)
            .to_dict()
        )

    def heartbeat(self, job_id, token):
        self.container.get(HeartbeatNightlyJob).execute(job_id, token)

    def cancel(self, job_id):
        return self.container.get(CancelNightlyJob).execute(job_id).to_dict()

    def recover(self):
        return [job.to_dict() for job in self.container.get(RecoverNightlyJobs).execute()]

    def quarantine(self, job_id):
        self.container.get(QuarantineNightlyJob).execute(job_id)

    def resolve(self, job_id, note):
        return self.container.get(ResolveNightlyJob).execute(job_id, note).to_dict()

    def save_report(self, job_id, expected_status, daily_result):
        return (
            self.container.get(SaveNightlyReport)
            .execute(job_id, expected_status, daily_result)
            .to_dict()
        )


class Outbox:
    """テストの準備・確認用。組み立ての場所のユースケースを呼び、従来の辞書の形で返す。"""

    def __init__(self, store):
        self.container = build_container(store)

    def enqueue(self, project_id, experiment_id, destination):
        return self.container.get(EnqueueDelivery).execute(project_id, experiment_id, destination)

    def list(self):
        return self.container.get(IDeliveryQueryService).find_all()

    def claim(self, destination, lease_seconds=300, *, event_id=None):
        return self.container.get(ClaimDelivery).execute(
            destination, lease_seconds, event_id=event_id
        )

    def recover(self):
        return self.container.get(RecoverDeliveries).execute()

    def finish(self, event_id, token, outcome, *, external_id=None, detail="", retry_after=0):
        return self.container.get(FinishDelivery).execute(
            event_id,
            token,
            outcome,
            external_id=external_id,
            detail=detail,
            retry_after=retry_after,
        )

    def acknowledge_webhook(self, event_id, token, detail):
        return self.container.get(AcknowledgeWebhook).execute(event_id, token, detail)

    def retry(self, event_id):
        return self.container.get(RetryDelivery).execute(event_id)

    def resolve(self, event_id, outcome, note, external_id=None):
        return self.container.get(ResolveDelivery).execute(event_id, outcome, note, external_id)
