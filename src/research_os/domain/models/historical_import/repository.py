"""取り込み済みの記録（historical_imports）を読むリポジトリの抽象。"""

from abc import ABC, abstractmethod


class IImportRecordRepository(ABC):
    @abstractmethod
    def find_latest(self, project_id, experiment_id) -> dict | None:
        """最新revisionの記録。"""

    @abstractmethod
    def find_by_revision(self, project_id, experiment_id, revision) -> dict:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def latest_revision(self, project_id, experiment_id) -> int | None: ...

    @abstractmethod
    def verify(self, record) -> None:
        """保存済みの成果物が欠けたり変わったりしていれば ResearchError。"""
