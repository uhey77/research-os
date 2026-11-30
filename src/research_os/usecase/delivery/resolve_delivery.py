from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.delivery import Delivery
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class ResolveDelivery:
    """送信結果不明（UNKNOWN）の配送を、本人が送信先と照合した根拠つきで確定する。

    呼び出し元は、旧送信処理が止まっていることと、送信先での結果を確かめてある前提。
    """

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, event_id, outcome, note, external_id=None):
        Delivery.check_resolution(outcome, note)
        with self.uow() as uow:
            delivery = uow.deliveries.find_by_id(event_id)
            timestamp = now()
            mapped = delivery.resolve(
                outcome=outcome,
                note=note,
                external_id=external_id,
                now=timestamp,
                target_external_id=uow.external_objects.find_external_id(*delivery.key),
            )
            if mapped is not None:
                uow.external_objects.save(*delivery.key, mapped, timestamp)
            uow.deliveries.update(delivery)
            uow.commit()
        return self.queries.get(event_id)
