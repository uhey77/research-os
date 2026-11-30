"""研究リポジトリのGitにあるTask本文の読み出し（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class ITaskRepository(ABC):
    @abstractmethod
    def materialize(self, value, config) -> dict:
        """受付APIのTask参照から、Gitの固定commitにあるTask本文を読んで夜間ジョブの仕様にする。"""
