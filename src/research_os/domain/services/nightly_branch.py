"""研究リポジトリの夜間用ブランチの操作（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod
from pathlib import Path


class INightlyBranch(ABC):
    @abstractmethod
    def prepare(self, spec, directory) -> tuple:
        """夜間用ブランチへ切り替える。(作業ディレクトリ, ブランチの状態, 元からあったuntracked) を返す。"""

    @abstractmethod
    def head_commit(self, workspace) -> str: ...

    @abstractmethod
    def commit(self, workspace, directory, before, message) -> str:
        """夜間の変更だけをcommitして、そのcommitを返す。"""

    @abstractmethod
    def save_review(self, workspace, directory, commit, before=frozenset()) -> None:
        """固定commitからの差分を、ジョブの記録に残す。"""

    @abstractmethod
    def finish(self, workspace, directory, spec, branch, before, stage="実装") -> None:
        """残りの変更をcommitし、研究リポジトリを元のブランチへ戻す。"""

    @abstractmethod
    def saved_report(self, directory) -> Path | None:
        """ジョブの記録に保存した実装レポートHTML。なければ None。"""
