from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.delivery import Delivery
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.delivery.rules import build_payload, validate_destination
from research_os.domain.models.delivery.status import SUPERSEDABLE
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class EnqueueDelivery:
    """検証済みの最新の取り込み記録を、送信先ごとの送信待ちに登録する。同じ版は二重に登録しない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, queries: IDeliveryQueryService):
        self.uow = uow
        self.queries = queries

    def execute(self, project_id, experiment_id, destination):
        validate_destination(destination)
        with self.uow() as uow:
            record = uow.import_records.find_latest(project_id, experiment_id)
            if record is None:
                raise ResearchError("指定した取り込み記録がありません")
            uow.import_records.verify(record)
            revision = record["spec"]["revision"]
            existing = uow.deliveries.find_by_revision(
                destination, project_id, experiment_id, revision
            )
            if existing is not None:
                event_id = existing.event_id
            else:
                event_id, payload = build_payload(record, destination, project_id, experiment_id)
                timestamp = now()
                # 未送信の古い版は、新しい版で置き換える
                for older in uow.deliveries.find_older_revisions(
                    destination, project_id, experiment_id, revision
                ):
                    if older.status in SUPERSEDABLE:
                        older.supersede(timestamp)
                        uow.deliveries.update(older)
                uow.deliveries.create(
                    Delivery.enqueue(
                        event_id=event_id,
                        destination=destination,
                        project_id=project_id,
                        experiment_id=experiment_id,
                        record=record,
                        payload=payload,
                        now=timestamp,
                    )
                )
                uow.commit()
        return self.queries.get(event_id)
