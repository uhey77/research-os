"""組み立ての場所（controllers/container.py）から、全ユースケースを取り出せる。"""

import tempfile
import unittest
from pathlib import Path

from research_os.controllers.container import build_container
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
from research_os.infrastructures.clock import CallableClock
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.daily.daily import BuildDaily
from research_os.usecase.daily.daily_notion import PublishDailyToNotion
from research_os.usecase.daily.slack_daily import AdoptLegacyDaily, DailyFactory
from research_os.usecase.delivery.acknowledge_webhook import AcknowledgeWebhook
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.deliver_to_notion import DeliverToNotion
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.finish_delivery import FinishDelivery
from research_os.usecase.delivery.recover_deliveries import RecoverDeliveries
from research_os.usecase.delivery.resolve_delivery import ResolveDelivery
from research_os.usecase.delivery.retry_delivery import RetryDelivery
from research_os.usecase.delivery.send_to_slack import SendToSlack
from research_os.usecase.delivery.sync import (
    ConfigureImmediateSync,
    NotifySlack,
    PrepareSync,
    SyncAfterImport,
)
from research_os.usecase.experiments.autonomy import (
    AutonomyStatus,
    CollectExperiment,
    ConfigureAutonomy,
    ExecuteExperiment,
    ReconcileExperiment,
)
from research_os.usecase.experiments.check_proposal import CheckProposal
from research_os.usecase.experiments.register_proposal import RegisterProposal
from research_os.usecase.experiments.reserve_experiment_time import ReserveExperimentTime
from research_os.usecase.experiments.runner import Coordinator
from research_os.usecase.experiments.settle_reservation import SettleReservation
from research_os.usecase.nightly.advance_nightly_job import AdvanceNightlyJob
from research_os.usecase.nightly.cancel_nightly_job import CancelNightlyJob
from research_os.usecase.nightly.claim_nightly_job import ClaimNightlyJob
from research_os.usecase.nightly.cloud_bridge import (
    PublishNightlyDaily,
    ResolveCloudJob,
    RunCloudJob,
)
from research_os.usecase.nightly.cloud_poll import PollCloudJobs
from research_os.usecase.nightly.codex_runner import ReportNightlyJob, RunNightlyJob
from research_os.usecase.nightly.heartbeat_nightly_job import HeartbeatNightlyJob
from research_os.usecase.nightly.intake import EnqueueCloudJob, ManageCloudJob
from research_os.usecase.nightly.quarantine_nightly_job import QuarantineNightlyJob
from research_os.usecase.nightly.recover_nightly_jobs import RecoverNightlyJobs
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob
from research_os.usecase.nightly.resolve_nightly_job import ResolveNightlyJob
from research_os.usecase.nightly.revise_nightly_job import ReviseNightlyJob
from research_os.usecase.nightly.save_nightly_report import SaveNightlyReport

USECASES = [
    AdoptLegacyDaily,
    DailyFactory,
    EnqueueCloudJob,
    ManageCloudJob,
    BuildDaily,
    AutonomyStatus,
    CollectExperiment,
    ConfigureAutonomy,
    ExecuteExperiment,
    ReconcileExperiment,
    Coordinator,
    DeliverToNotion,
    ExportToNotion,
    SendToSlack,
    ConfigureImmediateSync,
    NotifySlack,
    PrepareSync,
    SyncAfterImport,
    PublishDailyToNotion,
    PublishNightlyDaily,
    ResolveCloudJob,
    RunCloudJob,
    PollCloudJobs,
    ReportNightlyJob,
    RunNightlyJob,
    AcknowledgeWebhook,
    ClaimDelivery,
    EnqueueDelivery,
    FinishDelivery,
    RecoverDeliveries,
    ResolveDelivery,
    RetryDelivery,
    CheckProposal,
    RegisterProposal,
    ReserveExperimentTime,
    SettleReservation,
    AdvanceNightlyJob,
    CancelNightlyJob,
    ClaimNightlyJob,
    HeartbeatNightlyJob,
    QuarantineNightlyJob,
    RecoverNightlyJobs,
    RegisterNightlyJob,
    ResolveNightlyJob,
    ReviseNightlyJob,
    SaveNightlyReport,
]
PORTS = [
    IDailyQueryRepository,
    IResearchRepository,
    IBridgeJournal,
    ICodexProcess,
    IContainerRuntime,
    IGitReader,
    INotion,
    ISlackWebhook,
    IIntakeApi,
    IExperimentSources,
    IExperimentWorkspace,
    INightlyBranch,
    ITaskRepository,
    IFileWriter,
    IClock,
    IUnitOfWorkFactory,
    INightlyJobQueryRepository,
    IDeliveryQueryService,
    IDestinationBindingQueryRepository,
    IProposalQueryRepository,
    IReservationQueryRepository,
    IExecutionAttemptQueryRepository,
]


class ContainerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "state")

    def test_every_usecase_and_port_resolves(self):
        container = build_container(self.store)
        for cls in [*USECASES, *PORTS]:
            with self.subTest(cls=cls.__name__):
                self.assertIsInstance(container.get(cls), cls)

    def test_clock_can_be_replaced(self):
        container = build_container(self.store, clock=CallableClock(lambda: 42.0))
        self.assertEqual(container.get(ClaimNightlyJob).clock(), 42.0)
        self.assertEqual(container.get(RecoverNightlyJobs).clock(), 42.0)


if __name__ == "__main__":
    unittest.main()
