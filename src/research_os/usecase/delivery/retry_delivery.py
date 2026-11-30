from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class RetryDelivery:
    """未配送が確認された配送（FAILED）を、送信待ちに戻す。新しい版があれば置き換え済みにする。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, event_id):
        with self.uow() as uow:
            delivery = uow.deliveries.find_by_id(event_id)
            delivery.retry(
                latest_revision=uow.import_records.latest_revision(
                    delivery.project_id, delivery.experiment_id
                ),
                now=now(),
            )
            uow.deliveries.update(delivery)
            uow.commit()
        return self.queries.get(event_id)
