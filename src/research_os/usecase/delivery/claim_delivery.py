from uuid import uuid4

from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.delivery.rules import time_after
from research_os.domain.models.delivery.status import SUPERSEDABLE
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.services.delivery_selection import select_next_delivery
from research_os.usecase.delivery.recover_deliveries import expire_deliveries


class ClaimDelivery:
    """送信先の配送を1件取得し、送信試行を始める。送信処理だけが使う。

    期限切れのleaseでは再送しない。旧送信処理を止め、送信先と照合してからUNKNOWNを閉じる。
    """

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, destination, lease_seconds=300, *, event_id=None):
        lease_until = time_after(lease_seconds)
        with self.uow() as uow:
            expire_deliveries(uow)
            timestamp = now()
            # 新しい版が取り込まれていれば、送信待ちの古い版は送らない
            for delivery in uow.deliveries.find_by_statuses(SUPERSEDABLE):
                latest = uow.import_records.latest_revision(
                    delivery.project_id, delivery.experiment_id
                )
                if delivery.is_stale(latest):
                    delivery.supersede(timestamp)
                    uow.deliveries.update(delivery)
            chosen = select_next_delivery(
                uow.deliveries.find_pending(destination),
                deliveries=uow.deliveries,
                now=timestamp,
                event_id=event_id,
            )
            if chosen is None:
                uow.commit()
                return None
            uow.import_records.verify(
                uow.import_records.find_by_revision(
                    chosen.project_id, chosen.experiment_id, chosen.revision
                )
            )
            chosen.start_attempt(token=str(uuid4()), lease_until=lease_until, now=timestamp)
            uow.deliveries.update(chosen)
            uow.commit()
        return self.queries.get(chosen.event_id)
