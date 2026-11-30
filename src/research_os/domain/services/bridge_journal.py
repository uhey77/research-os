"""受付APIとの接続台帳と、接続処理の排他ロック（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager


class IBridgeJournal(ABC):
    @abstractmethod
    def get(self, job_id) -> dict | None: ...

    @abstractmethod
    def unsettled(self) -> list[dict]:
        """完了受領（ACK）前の接続。古い順。"""

    @abstractmethod
    def job_ids(self) -> set[str]: ...

    @abstractmethod
    def reserve(self, job_id, base_url, spec) -> None: ...

    @abstractmethod
    def save(
        self, job_id, phase, *, token=None, receipt=None, evidence=None, detail=""
    ) -> None: ...

    @abstractmethod
    def public(self, job_id) -> dict:
        """本人に見せる接続の状態。"""

    @abstractmethod
    def exclusive(self) -> AbstractContextManager:
        """別の接続処理と同時に動かないためのロック。取れなければ ResearchError。"""
