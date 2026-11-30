"""状態ディレクトリ（台帳・取り込み済みの記録・成果物）の抽象。実装は infrastructures にある。"""

from abc import ABC, abstractmethod
from pathlib import Path


class IStateStore(ABC):
    """ユースケースが使う範囲。root の下に夜間ジョブ・実験・Dailyの記録を置く。"""

    root: Path

    @abstractmethod
    def records(self) -> list[dict]:
        """取り込み済みの記録（新しい順）。"""

    @abstractmethod
    def latest(self, project_id, experiment_id) -> dict | None: ...

    @abstractmethod
    def import_results(self, path) -> tuple[dict, bool]: ...

    @abstractmethod
    def save_import(
        self, spec, summary, blobs, snapshot, *, execution=None, record_type="HISTORICAL_IMPORT"
    ) -> tuple[dict, bool]: ...

    @abstractmethod
    def verify(self, record) -> None:
        """保存済みの成果物が欠けたり変わったりしていれば ResearchError。"""
