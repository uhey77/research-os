"""Cloudflare受付APIへの接続（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod

from research_os.domain.models.settings import BridgeConfig


class IIntakeClient(ABC):
    @abstractmethod
    def request(self, path, payload=None) -> dict:
        """エラーの状態コードなら HTTPStatusError。"""


class IIntakeApi(ABC):
    @abstractmethod
    def configuration(self, path) -> BridgeConfig:
        """接続設定のファイルを読む。"""

    @abstractmethod
    def connect(self, base_url, token_name="RESEARCH_OS_MAC_TOKEN", default=None) -> IIntakeClient:
        """環境変数 token_name の秘密値で、受付APIのクライアントを作る。"""
