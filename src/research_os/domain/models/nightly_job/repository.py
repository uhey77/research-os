"""夜間ジョブのリポジトリの抽象。実装は infrastructures にある。"""

from abc import ABC, abstractmethod

from research_os.domain.models.nightly_job.job import NightlyJob
from research_os.domain.models.nightly_job.status import JobStatus


class INightlyJobRepository(ABC):
    """書き込み用。UoW のトランザクションの中で、ロックした行を読んで書き戻す。"""

    @abstractmethod
    def find_by_id(self, job_id) -> NightlyJob:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def find_by_id_or_none(self, job_id) -> NightlyJob | None: ...

    @abstractmethod
    def find_by_id_or_slot(self, job_id, project_id, scheduled_date, kind) -> NightlyJob | None:
        """同じIDか、同じ夜間枠（project・予定日・種別）のジョブ。"""

    @abstractmethod
    def find_by_statuses(self, statuses: frozenset[JobStatus]) -> list[NightlyJob]: ...

    @abstractmethod
    def exists_with_status(self, statuses: frozenset[JobStatus]) -> bool: ...

    @abstractmethod
    def create(self, job: NightlyJob) -> None: ...

    @abstractmethod
    def update(self, job: NightlyJob) -> None: ...


class INightlyJobQueryRepository(ABC):
    """読み取り専用。トランザクションを取らない。"""

    @abstractmethod
    def find_by_id(self, job_id) -> NightlyJob:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def find_all(self) -> list[NightlyJob]:
        """登録順。"""
