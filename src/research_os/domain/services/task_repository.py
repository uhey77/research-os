"""研究リポジトリのGitにあるTask本文の読み出し（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class ITaskRepository(ABC):
    @abstractmethod
    def materialize(self, value, config) -> dict:
        """受付APIのTask参照から、Gitの固定commitにあるTask本文を読んで夜間ジョブの仕様にする。"""

    @abstractmethod
    def build(
        self, config, project_id, task_id, job_id, not_before, deadline, *, weekly=False
    ) -> dict:
        """Gitの固定commitにあるTask本文から、受付APIへ渡すTask参照を作る。"""

    @abstractmethod
    def resolve_commit(self, repository, ref, *, fetch=True) -> str:
        """研究リポジトリの ref が指す commit。"""
