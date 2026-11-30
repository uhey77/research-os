"""依存の組み立て（Composition Root）。インターフェースに実装を結び付けるのはここだけ。"""

from injector import Binder, CallableProvider, Injector, Module

from research_os.domain.models.clock import IClock
from research_os.domain.models.daily.repository import IDailyQueryRepository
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
from research_os.domain.services.bridge_journal import IBridgeJournal
from research_os.domain.services.codex_process import ICodexProcess
from research_os.domain.services.container_runtime import IContainerRuntime
from research_os.domain.services.experiment_sources import IExperimentSources, IExperimentWorkspace
from research_os.domain.services.file_writer import IFileWriter
from research_os.domain.services.git_reader import IGitReader
from research_os.domain.services.intake_api import IIntakeApi
from research_os.domain.services.nightly_branch import INightlyBranch
from research_os.domain.services.notion import INotion
from research_os.domain.services.research_repository import IResearchRepository
from research_os.domain.services.slack_webhook import ISlackWebhook
from research_os.domain.services.task_repository import ITaskRepository
from research_os.infrastructures.clock import SystemClock
from research_os.infrastructures.cloudflare.bridge_journal import Journal
from research_os.infrastructures.cloudflare.cloudflare_client import CloudflareIntakeApi
from research_os.infrastructures.codex.codex_process import CodexProcess
from research_os.infrastructures.docker.docker_runner import DockerRuntime
from research_os.infrastructures.files import AtomicFileWriter
from research_os.infrastructures.git.experiment_sources import GitExperimentSources
from research_os.infrastructures.git.experiment_workspace import GitExperimentWorkspace
from research_os.infrastructures.git.nightly_branch import GitNightlyBranch
from research_os.infrastructures.git.research_repo import GitResearchRepository
from research_os.infrastructures.git.task_repository import GitTaskRepository
from research_os.infrastructures.git.vcs import GitReader
from research_os.infrastructures.notion.notion_http import NotionPages
from research_os.infrastructures.slack.slack import SlackWebhook
from research_os.infrastructures.sqlite.daily_repository import SqliteDailyQueryRepository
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
        files = AtomicFileWriter()
        binder.bind(IFileWriter, to=files)
        binder.bind(IExperimentSources, to=GitExperimentSources())
        binder.bind(IExperimentWorkspace, to=GitExperimentWorkspace(files))
        binder.bind(INightlyBranch, to=GitNightlyBranch())
        binder.bind(IResearchRepository, to=GitResearchRepository())
        binder.bind(IDailyQueryRepository, to=SqliteDailyQueryRepository(self.store))
        binder.bind(ITaskRepository, to=GitTaskRepository())
        binder.bind(IIntakeApi, to=CloudflareIntakeApi())
        binder.bind(INotion, to=NotionPages(self.store))
        binder.bind(IContainerRuntime, to=DockerRuntime())
        binder.bind(ICodexProcess, to=CodexProcess())
        binder.bind(IGitReader, to=GitReader())
        binder.bind(ISlackWebhook, to=SlackWebhook(self.store))
        # 作るときに台帳ファイルの権限を直すので、使うときに初めて作る
        binder.bind(IBridgeJournal, to=CallableProvider(lambda: Journal(self.store)))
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
