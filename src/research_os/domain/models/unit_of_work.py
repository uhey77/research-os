"""書き込みのトランザクション境界（Unit of Work）の抽象。"""

from abc import ABC, abstractmethod

from research_os.domain.models.cloud_bridge.repository import ICloudBridgeRepository
from research_os.domain.models.daily.repository import IDailyRepository
from research_os.domain.models.delivery.repository import (
    IDeliveryRepository,
    IDestinationBindingRepository,
    IExternalObjectRepository,
)
from research_os.domain.models.experiment.repository import (
    IExecutionAttemptRepository,
    IProposalRepository,
    IReservationRepository,
)
from research_os.domain.models.historical_import.repository import IImportRecordRepository
from research_os.domain.models.nightly_job.repository import INightlyJobRepository


class IUnitOfWork(ABC):
    """with の間を1つのトランザクションにする。commit しないまま抜けると取り消す。"""

    nightly_jobs: INightlyJobRepository
    cloud_bridge: ICloudBridgeRepository
    deliveries: IDeliveryRepository
    external_objects: IExternalObjectRepository
    destination_bindings: IDestinationBindingRepository
    import_records: IImportRecordRepository
    executions: IExecutionAttemptRepository
    proposals: IProposalRepository
    reservations: IReservationRepository
    daily: IDailyRepository

    @abstractmethod
    def __enter__(self) -> IUnitOfWork: ...

    @abstractmethod
    def __exit__(self, exc_type, exc, traceback) -> None: ...

    @abstractmethod
    def commit(self) -> None: ...


class IUnitOfWorkFactory(ABC):
    """書き込みのたびに新しい UoW を作る。"""

    @abstractmethod
    def __call__(self) -> IUnitOfWork: ...
