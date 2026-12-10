from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.status import DeliveryStatus
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


def expire_deliveries(uow):
    """同じトランザクションの中で、期限切れの送信試行を閉じる。閉じた件数を返す。"""
    timestamp = now()
    expired = [
        delivery
        for delivery in uow.deliveries.find_by_statuses(frozenset({DeliveryStatus.IN_FLIGHT}))
        if delivery.lease_expired(timestamp)
    ]
    for delivery in expired:
        delivery.expire_lease(timestamp)
        uow.deliveries.update(delivery)
    return len(expired)


class RecoverDeliveries:
    """leaseが切れた送信試行を、送信結果不明（UNKNOWN）にする。自動では再送しない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory):
        self.uow = uow

    def execute(self):
        with self.uow() as uow:
            count = expire_deliveries(uow)
            uow.commit()
        return {"unknown": count}
