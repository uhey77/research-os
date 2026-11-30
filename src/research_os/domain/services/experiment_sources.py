"""実験仕様が指すコード・入力の照合と、作業領域の用意（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod
from pathlib import Path


class IExperimentSources(ABC):
    @abstractmethod
    def verify(self, spec) -> dict:
        """固定commit・依存ロック・入力ファイルを照合し、確認した内容を返す。合わなければ ResearchError。"""

    @abstractmethod
    def repository_root(self, repository) -> Path:
        """研究リポジトリのGitのルート。"""


class IExperimentWorkspace(ABC):
    @abstractmethod
    def stage(self, spec, destination) -> dict:
        """固定commitのファイルと照合済みの入力を、作業領域へ写す。リンクは範囲内だけ許す。"""
