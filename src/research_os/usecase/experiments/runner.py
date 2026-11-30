"""Run lifecycle for an isolated execution adapter; no production adapter enabled."""

import copy
import time
from uuid import uuid4

from injector import inject

from research_os.domain.models.clock import IClock, now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.execution import UNSETTLED, ExecutionAttempt
from research_os.domain.models.experiment.repository import IExecutionAttemptQueryRepository
from research_os.domain.models.experiment.spec import validate
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.experiment_sources import IExperimentSources, IExperimentWorkspace


class UnconfiguredAdapter:
    def spawn(self, spec, run, workspace):
        raise ResearchError("OS隔離済みの実行アダプターが未設定です")

    def authorize(self, spec_hash, spec):
        raise ResearchError("本人承認とOS隔離を検証する実行アダプターが未設定です")


class Coordinator:
    """The adapter must enforce authorization, environment, network and process isolation.

    This module is a lifecycle engine, not an authorization boundary. The default
    adapter rejects everything; only synthetic tests inject an implementation.
    """

    @inject
    def __init__(
        self,
        store: IStateStore,
        uow: IUnitOfWorkFactory,
        queries: IExecutionAttemptQueryRepository,
        clock: IClock,
        sources: IExperimentSources,
        stager: IExperimentWorkspace,
    ):
        self.sources = sources
        self.stager = stager
        self.store, self.adapter = store, UnconfiguredAdapter()
        self.clock, self.sleep = clock, time.sleep
        self.uow = uow
        self.queries = queries

    def with_adapter(self, adapter):
        """この実行だけで使う隔離実行のアダプターを付けた写しを返す。"""
        configured = copy.copy(self)
        configured.adapter = adapter
        return configured

    def event(self, attempt, status, detail="", exit_code=None):
        with self.uow() as uow:
            execution = uow.executions.find_by_id(attempt)
            execution.record(status=status, detail=detail, exit_code=exit_code, now=now())
            uow.executions.update(execution)
            uow.commit()

    def list(self):
        return [execution.to_dict() for execution in self.queries.find_all()]

    def execute(self, spec, *, cancelled=lambda: False):
        spec = validate(spec)
        self.sources.verify(spec)
        fingerprint = digest(canonical(spec).encode())
        self.adapter.authorize(fingerprint, spec)
        # A single whole-spec attempt; per-run outcomes are retained in its event stream.
        attempt = str(uuid4())
        with self.uow() as uow:
            uow.executions.create(
                ExecutionAttempt.start(
                    attempt_id=attempt,
                    spec_hash=fingerprint,
                    now=now(),
                    has_unsettled=uow.executions.exists_with_status(UNSETTLED),
                    has_same_spec=uow.executions.exists_with_spec_hash(fingerprint),
                )
            )
            uow.commit()
        process = None
        spawn_attempted = False
        deadline = self.clock() + spec["limits"]["max_elapsed_seconds"]
        try:
            workspace = self.store.root / "execution" / attempt
            self.stager.stage(spec, workspace)
            for run in spec["runs"]:
                spawn_attempted = False
                if cancelled() or self.clock() >= deadline:
                    self.event(attempt, "CANCELLED", "起動前に停止要求または期限超過")
                    return next(row for row in self.list() if row["attempt_id"] == attempt)
                # Revalidate authorization/expiry/revocation immediately before every spawn.
                self.adapter.authorize(fingerprint, spec)
                spawn_attempted = True
                process = self.adapter.spawn(spec, run, workspace)
                self.event(
                    attempt,
                    "RUNNING",
                    canonical({"run_key": run["key"], "identity": process.identity}),
                )
                while process.poll() is None:
                    if cancelled() or self.clock() >= deadline:
                        process.stop()
                        if process.poll() is None:
                            self.event(attempt, "UNKNOWN", "停止を確認できません。再投入禁止")
                        else:
                            self.event(
                                attempt, "CANCELLED", "停止要求または期限超過", process.poll()
                            )
                        return next(row for row in self.list() if row["attempt_id"] == attempt)
                    self.sleep(0.05)
                code = process.poll()
                self.event(
                    attempt, "RUNNING", canonical({"run_key": run["key"], "exit_code": code})
                )
                process = None
                if code != 0:
                    self.event(attempt, "FAILED", "条件失敗。残りの条件は未実行", code)
                    return next(row for row in self.list() if row["attempt_id"] == attempt)
            self.event(attempt, "COLLECTING", "全コマンド終了。成果物の検証は未完了", 0)
        except BaseException:
            if process is not None:
                try:
                    process.stop()
                except Exception:
                    pass
            self.event(
                attempt,
                "UNKNOWN" if spawn_attempted else "FAILED",
                "起動・実行・記録の中断。再投入前に照合が必要",
            )
            raise
        return next(row for row in self.list() if row["attempt_id"] == attempt)
