"""未配送が確認された配送（FAILED）を、送信待ちに戻す。新しい版があれば置き換え済みにする。"""

from research_os.domain.models.clock import now


class RetryDelivery:
    def __init__(self, uow, queries):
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
