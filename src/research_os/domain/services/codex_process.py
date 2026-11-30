"""夜間のCodexの起動と監視（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class ICodexProcess(ABC):
    @abstractmethod
    def settings(self, value):
        """モデルの指定を検査する。指定がなければ None（Codexの既定）。"""

    @abstractmethod
    def final_schema(self) -> dict:
        """Codexの最終出力に求めるJSONの形式。"""

    @abstractmethod
    def preflight(self, executable, directory, deadline) -> None:
        """ChatGPT認証と利用枠を、期限内に確かめる。使えなければ ResearchError。"""

    @abstractmethod
    def start(self, executable, workspace, directory, model, *, final, stdin, stdout, stderr):
        """APIキーなどを除いた環境で、新しいプロセスグループとして起動する。"""

    @abstractmethod
    def start_chat(self, executable, repository, directory, model, *, stdin, stdout, stderr):
        """Slack Dailyの壁打ち用に、読み取り専用で研究リポジトリを読むCodexを起動する。"""

    @abstractmethod
    def stop(self, process) -> None:
        """プロセスグループごと止める。"""

    @abstractmethod
    def log_limit_exceeded(self, logs) -> bool: ...

    @abstractmethod
    def keep_awake(self):
        """実行中にMacがスリープしないようにする。止めるときは stop_keep_awake に渡す。"""

    @abstractmethod
    def stop_keep_awake(self, awake) -> None: ...

    @abstractmethod
    def read_final(self, path) -> dict:
        """Codexの最終出力を読み、形式を検査する。"""
