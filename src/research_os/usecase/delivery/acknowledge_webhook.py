"""SlackのWebhookが受理したことを、送信成功として記録する（メッセージIDはない）。"""

from research_os.domain.models.clock import now


class AcknowledgeWebhook:
    def __init__(self, uow, queries):
        self.uow = uow
        self.queries = queries

    def execute(self, event_id, token, detail):
        with self.uow() as uow:
            delivery = uow.deliveries.find_by_id(event_id)
            delivery.acknowledge_webhook(token=token, detail=detail, now=now())
            uow.deliveries.update(delivery)
            uow.commit()
        return self.queries.get(event_id)
