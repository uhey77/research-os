"""依存の組み立て（Composition Root）。インターフェースに実装を結び付けるのはここだけ。"""

from injector import Binder, Injector, Module

from research_os.domain.models.clock import IClock
from research_os.domain.models.delivery.repository import (
    IDeliveryQueryService,
    IDestinationBindingQueryRepository,
)
from research_os.domain.models.experiment.repository import (
    IExecutionAttemptQueryRepository,
    IProposalQueryRepository,
    IReservationQueryRepository,
)
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.services.file_writer import IFileWriter
from research_os.infrastructures.clock import SystemClock
from research_os.infrastructures.files import AtomicFileWriter
from research_os.infrastructures.sqlite.delivery_repository import (
    SqliteDeliveryQueryService,
    SqliteDestinationBindingQueryRepository,
)
from research_os.infrastructures.sqlite.experiment_repository import (
    SqliteExecutionAttemptQueryRepository,
    SqliteProposalQueryRepository,
    SqliteReservationQueryRepository,
)
from research_os.infrastructures.sqlite.nightly_job_repository import (
    SqliteNightlyJobQueryRepository,
)
from research_os.infrastructures.sqlite.store import Store
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWorkFactory


class StateModule(Module):
    """1つの状態ディレクトリ（Store）に対する実装。"""

    def __init__(self, store: Store, clock: IClock | None = None):
        self.store = store
        self.clock = clock or SystemClock()

    def configure(self, binder: Binder):
        binder.bind(Store, to=self.store)
        binder.bind(IStateStore, to=self.store)
        binder.bind(IClock, to=self.clock)
        binder.bind(IFileWriter, to=AtomicFileWriter())
        binder.bind(IUnitOfWorkFactory, to=SqliteUnitOfWorkFactory(self.store))
        binder.bind(INightlyJobQueryRepository, to=SqliteNightlyJobQueryRepository(self.store))
        binder.bind(IDeliveryQueryService, to=SqliteDeliveryQueryService(self.store))
        binder.bind(
            IDestinationBindingQueryRepository,
            to=SqliteDestinationBindingQueryRepository(self.store),
        )
        binder.bind(IProposalQueryRepository, to=SqliteProposalQueryRepository(self.store))
        binder.bind(IReservationQueryRepository, to=SqliteReservationQueryRepository(self.store))
        binder.bind(
            IExecutionAttemptQueryRepository, to=SqliteExecutionAttemptQueryRepository(self.store)
        )


def build_container(store, *, clock=None) -> Injector:
    return Injector([StateModule(store, clock)])
