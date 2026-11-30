"""実験（実行の試行・実行仕様・時間予約）のリポジトリの抽象。実装は infrastructures にある。"""

from abc import ABC, abstractmethod

from research_os.domain.models.experiment.execution import ExecutionAttempt, ExecutionStatus
from research_os.domain.models.experiment.proposal import ExperimentProposal
from research_os.domain.models.experiment.reservation import Reservation


class IExecutionAttemptRepository(ABC):
    @abstractmethod
    def find_by_id(self, attempt_id) -> ExecutionAttempt:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def exists_with_status(self, statuses: frozenset[ExecutionStatus]) -> bool: ...

    @abstractmethod
    def exists_with_spec_hash(self, spec_hash) -> bool: ...

    @abstractmethod
    def create(self, attempt: ExecutionAttempt) -> None: ...

    @abstractmethod
    def update(self, attempt: ExecutionAttempt) -> None: ...


class IExecutionAttemptQueryRepository(ABC):
    @abstractmethod
    def find_all(self) -> list[ExecutionAttempt]:
        """開始順。"""


class IProposalRepository(ABC):
    @abstractmethod
    def find_by_key(self, project_id, experiment_id, revision) -> ExperimentProposal | None: ...

    @abstractmethod
    def create(self, proposal: ExperimentProposal) -> None: ...


class IProposalQueryRepository(ABC):
    @abstractmethod
    def find_all(self) -> list[ExperimentProposal]:
        """登録順。"""


class IReservationRepository(ABC):
    @abstractmethod
    def find_by_spec_hash_or_none(self, spec_hash) -> Reservation | None: ...

    @abstractmethod
    def exists_with_status(self, status) -> bool: ...

    @abstractmethod
    def exists_with_spec_hash(self, spec_hash) -> bool: ...

    @abstractmethod
    def used_seconds(self, day) -> int:
        """その日に予約した秒数の合計（結果に関係なく数える）。"""

    @abstractmethod
    def create(self, reservation: Reservation) -> None: ...

    @abstractmethod
    def update(self, reservation: Reservation) -> None: ...


class IReservationQueryRepository(ABC):
    @abstractmethod
    def find_all(self) -> list[Reservation]:
        """予約順。"""
