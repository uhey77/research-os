"""研究リポジトリへの本人名義の操作（Port）。実装は infrastructures にある。"""

from abc import ABC, abstractmethod


class IResearchRepository(ABC):
    @abstractmethod
    def sync_local_main(self, repository) -> dict:
        """手元のmainをorigin/mainへ早送りする。state（updated・current・skipped・failed）を返す。"""

    @abstractmethod
    def push_task(self, repository, project_id, task_id, revision, body) -> tuple[str, str]:
        """Taskをmainへcommit・pushし、(task_id, commit) を返す。task_id が None なら採番する。"""

    @abstractmethod
    def open_pull_request(self, repository, job) -> dict | None:
        """夜間の変更のPRを作る。変更がなければ None。"""

    @abstractmethod
    def pull_request_state(self, repository, url) -> str | None: ...

    @abstractmethod
    def merge_pull_request(self, repository, url) -> None: ...
