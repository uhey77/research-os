"""研究リポジトリのGitオブジェクトの読み出し（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class IGitReader(ABC):
    @abstractmethod
    def show(self, repository, object_name, *, timeout, error) -> bytes:
        """`<commit>:<path>` の内容を返す。読めなければ `error` の ResearchError。"""
