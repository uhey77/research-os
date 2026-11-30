"""配送（送信待ち）のユースケースをまとめた窓口。返り値は従来の台帳と同じ辞書の形。

段階3で Injector から各ユースケースを直接受け取る形にしたら、この窓口は消す。
"""

from research_os.infrastructures.sqlite.delivery_repository import SqliteDeliveryQueryService
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWork
from research_os.usecase.delivery.acknowledge_webhook import AcknowledgeWebhook
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery
from research_os.usecase.delivery.finish_delivery import FinishDelivery
from research_os.usecase.delivery.recover_deliveries import RecoverDeliveries
from research_os.usecase.delivery.resolve_delivery import ResolveDelivery
from research_os.usecase.delivery.retry_delivery import RetryDelivery


class Outbox:
    def __init__(self, store):
        def uow():
            return SqliteUnitOfWork(store)

        self.queries = SqliteDeliveryQueryService(store)
        self._enqueue = EnqueueDelivery(uow, self.queries)
        self._claim = ClaimDelivery(uow, self.queries)
        self._recover = RecoverDeliveries(uow)
        self._finish = FinishDelivery(uow, self.queries)
        self._acknowledge = AcknowledgeWebhook(uow, self.queries)
        self._retry = RetryDelivery(uow, self.queries)
        self._resolve = ResolveDelivery(uow, self.queries)

    def enqueue(self, project_id, experiment_id, destination):
        return self._enqueue.execute(project_id, experiment_id, destination)

    def list(self):
        return self.queries.find_all()

    def claim(self, destination, lease_seconds=300, *, event_id=None):
        return self._claim.execute(destination, lease_seconds, event_id=event_id)

    def recover(self):
        return self._recover.execute()

    def finish(self, event_id, token, outcome, *, external_id=None, detail="", retry_after=0):
        return self._finish.execute(
            event_id,
            token,
            outcome,
            external_id=external_id,
            detail=detail,
            retry_after=retry_after,
        )

    def acknowledge_webhook(self, event_id, token, detail):
        return self._acknowledge.execute(event_id, token, detail)

    def retry(self, event_id):
        return self._retry.execute(event_id)

    def resolve(self, event_id, outcome, note, external_id=None):
        return self._resolve.execute(event_id, outcome, note, external_id)
