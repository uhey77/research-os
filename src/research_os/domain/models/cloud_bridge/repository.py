"""受付APIとの接続台帳のリポジトリの抽象。"""

from abc import ABC, abstractmethod

from research_os.domain.models.cloud_bridge.entry import BridgeEntry


class ICloudBridgeRepository(ABC):
    @abstractmethod
    def find_unsettled_or_job(self, job_id) -> list[BridgeEntry]:
        """完了受領（ACK）前の接続と、指定ジョブの接続。"""
