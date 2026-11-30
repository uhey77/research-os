"""Notionへの保存（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class INotionClient(ABC):
    @abstractmethod
    def call(self, method, path, data=None) -> dict: ...


class INotion(ABC):
    @abstractmethod
    def connect(self) -> INotionClient:
        """保存済みの認証情報でクライアントを作る。"""

    @abstractmethod
    def schema(self, client, source) -> dict:
        """保存先のdata sourceの項目。"""

    @abstractmethod
    def save_page(
        self, client, *, source, schema, exported_properties, existing_page_id, record, attachment
    ) -> str:
        """実験のページを作るか更新し、読み戻して照合する。ページIDを返す。

        自動レポートの部分だけを置き換え、区切り線より下（本人の欄）には触れない。
        照合が合わなければ ResearchError。途中で失敗したら書き込み済みの可能性がある。
        """
