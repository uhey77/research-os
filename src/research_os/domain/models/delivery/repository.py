"""配送のリポジトリと読み取り用サービスの抽象。実装は infrastructures にある。"""

from abc import ABC, abstractmethod

from research_os.domain.models.delivery.delivery import Delivery
from research_os.domain.models.delivery.status import DeliveryStatus


class IDeliveryRepository(ABC):
    """書き込み用。UoW のトランザクションの中で、送信試行の履歴ごと読んで書き戻す。"""

    @abstractmethod
    def find_by_id(self, event_id) -> Delivery:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def find_by_revision(
        self, destination, project_id, experiment_id, revision
    ) -> Delivery | None: ...

    @abstractmethod
    def find_by_statuses(self, statuses: frozenset[DeliveryStatus]) -> list[Delivery]: ...

    @abstractmethod
    def find_older_revisions(
        self, destination, project_id, experiment_id, revision
    ) -> list[Delivery]: ...

    @abstractmethod
    def find_pending(self, destination) -> list[Delivery]:
        """登録順（created_at, event_id）。"""

    @abstractmethod
    def exists_with_status(self, key, statuses: frozenset[DeliveryStatus]) -> bool:
        """同じ送信先・実験（key）に、指定した状態の配送があるか。"""

    @abstractmethod
    def create(self, delivery: Delivery) -> None: ...

    @abstractmethod
    def update(self, delivery: Delivery) -> None: ...


class IExternalObjectRepository(ABC):
    """送信先の外部ID（Notionのページなど）と実験の対応付け。"""

    @abstractmethod
    def find_external_id(self, destination, project_id, experiment_id) -> str | None: ...

    @abstractmethod
    def save(self, destination, project_id, experiment_id, external_id, now) -> None: ...


class IDeliveryQueryService(ABC):
    """読み取り専用。配送・送信試行の履歴・外部IDをまとめた表示用の形を返す。"""

    @abstractmethod
    def get(self, event_id) -> dict:
        """存在しなければ ResearchError。"""

    @abstractmethod
    def find_all(self) -> list[dict]:
        """登録順。"""


class IDestinationBindingRepository(ABC):
    """送信先の別名と、その中身（Notionのdata source・研究ページ、Slackのワークスペース）の対応。"""

    @abstractmethod
    def find_config(self, destination) -> str | None:
        """登録済みの設定（正規化したJSON）。"""

    @abstractmethod
    def add(self, destination, config) -> None: ...


class IDestinationBindingQueryRepository(ABC):
    @abstractmethod
    def find_config(self, destination) -> str | None: ...
