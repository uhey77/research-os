"""実験を隔離して動かすコンテナ（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class IContainerRuntime(ABC):
    @abstractmethod
    def image_id(self, image) -> str:
        """イメージ名を、内容で決まる不変のIDにする。"""

    @abstractmethod
    def adapter(self, policy, fingerprint, deadline):
        """Coordinator が使う隔離実行のアダプタ（ネットワーク遮断・読み取り専用・資源の上限つき）。"""

    @abstractmethod
    def inspect(self, name) -> dict:
        """コンテナの状態（Running・Status・ExitCode など）。"""

    @abstractmethod
    def logs(self, name) -> str: ...
