from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class AcknowledgeWebhook:
    """SlackのWebhookが受理したことを、送信成功として記録する（メッセージIDはない）。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, event_id, token, detail):
        with self.uow() as uow:
            delivery = uow.deliveries.find_by_id(event_id)
            delivery.acknowledge_webhook(token=token, detail=detail, now=now())
            uow.deliveries.update(delivery)
            uow.commit()
        return self.queries.get(event_id)
