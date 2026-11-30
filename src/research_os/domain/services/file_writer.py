from abc import ABC, abstractmethod


class IFileWriter(ABC):
    @abstractmethod
    def write(self, path, data: bytes) -> None:
        """書きかけの内容が見えないよう、まとめて置き換える。"""
