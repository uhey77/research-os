"""Slack Dailyの台帳（受信箱・会話履歴・Task案・朝の報告・PR）のリポジトリの抽象。"""

from abc import ABC, abstractmethod


class IDailyRepository(ABC):
    """書き込み用。UoW の中で使う。"""

    @abstractmethod
    def add_message(self, ts, thread, user_id, text, channel_id) -> bool:
        """受信した投稿を PENDING で保存する。同じ投稿が保存済みなら False。"""

    @abstractmethod
    def finish_message(self, ts, status, detail) -> None: ...

    @abstractmethod
    def remember(self, ts, thread, role, text) -> None:
        """会話履歴（Codexへの入力）に1件残す。保存済みなら何もしない。"""

    @abstractmethod
    def propose(self, thread, body_json) -> None:
        """スレッドのTask案を差し替える。前の案は SUPERSEDED にする。"""

    @abstractmethod
    def mark_pushed(self, proposal_id, task_id, revision, commit) -> None: ...

    @abstractmethod
    def mark_registered(self, proposal_id, job_id) -> None: ...

    @abstractmethod
    def record_morning(self, project_id, day, ts, job_id) -> None: ...

    @abstractmethod
    def record_pull_request(self, job_id, branch, commit, url) -> None: ...

    @abstractmethod
    def adopt_legacy(self, channel_id, project_id) -> None:
        """チャンネル・projectが空の受信箱・朝の報告を、指定の研究のものにする。"""


class IDailyQueryRepository(ABC):
    """読み取り用。"""

    @abstractmethod
    def pending(self, channel_id) -> list[dict]: ...

    @abstractmethod
    def history(self, thread) -> list[dict]:
        """会話履歴（role・text）を古い順に返す。"""

    @abstractmethod
    def latest_proposal(self, thread) -> dict | None:
        """スレッドの最新の有効なTask案（PROPOSED・PUSHED・REGISTERED）。"""

    @abstractmethod
    def morning_posted(self, project_id, day) -> bool: ...

    @abstractmethod
    def find_pull_request(self, job_id=None) -> dict | None:
        """記録したPR（job_id・branch・commit・url）。job_id を省略すると最新のもの。"""

    @abstractmethod
    def registered(self, spec) -> bool:
        """Slack Dailyの「登録」で今夜の枠に入れたTask参照と完全に一致するか。"""
