"""SlackのIncoming Webhookへの投稿（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class ISlackWebhook(ABC):
    @abstractmethod
    def read_url(self, destination) -> str:
        """送信先のWebhook URL。未設定なら ResearchError。"""

    @abstractmethod
    def configured(self, destination) -> bool: ...

    @abstractmethod
    def validate(self, url, team_id) -> None:
        """登録したワークスペースのWebhookでなければ ResearchError。"""

    @abstractmethod
    def message(self, event) -> dict:
        """送信待ちの内容から、投稿する本文を作る。"""

    @abstractmethod
    def post(self, url, body) -> tuple[str, str, int]:
        """(結果, 詳細, 再試行までの秒数)。応答本文や例外の内容は返さない。POSTは繰り返さない。"""
