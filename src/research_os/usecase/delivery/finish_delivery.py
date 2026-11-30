"""送信処理が、送信試行の結果を記録する。FAILED は未配送が確認できたときだけ使う。"""

from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.delivery import Delivery
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.delivery.rules import time_after
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class FinishDelivery:
    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, event_id, token, outcome, *, external_id=None, detail="", retry_after=0):
        Delivery.check_outcome(outcome)
        available_at = time_after(retry_after)
        with self.uow() as uow:
            delivery = uow.deliveries.find_by_id(event_id)
            timestamp = now()
            mapped = delivery.finish(
                token=token,
                outcome=outcome,
                external_id=external_id,
                detail=detail,
                available_at=available_at,
                now=timestamp,
                target_external_id=uow.external_objects.find_external_id(*delivery.key),
            )
            if mapped is not None:
                uow.external_objects.save(*delivery.key, mapped, timestamp)
            uow.deliveries.update(delivery)
            uow.commit()
        return self.queries.get(event_id)
