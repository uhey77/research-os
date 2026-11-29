"""SQLite の Unit of Work。BEGIN IMMEDIATE で書き込みロックを取ってから読む。"""

from research_os.domain.models.unit_of_work import IUnitOfWork
from research_os.infrastructures.sqlite.cloud_bridge_repository import SqliteCloudBridgeRepository
from research_os.infrastructures.sqlite.nightly_job_repository import SqliteNightlyJobRepository


class SqliteUnitOfWork(IUnitOfWork):
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        self._connection = self.store.connection()
        self.db = self._connection.__enter__()
        try:
            self.db.execute("BEGIN IMMEDIATE")
        except BaseException as exc:
            self._connection.__exit__(type(exc), exc, exc.__traceback__)
            raise
        self.nightly_jobs = SqliteNightlyJobRepository(self.db)
        self.cloud_bridge = SqliteCloudBridgeRepository(self.db)
        return self

    def commit(self):
        self.db.commit()

    def __exit__(self, exc_type, exc, traceback):
        # commit していない変更は、接続を閉じると取り消される
        try:
            if self.db.in_transaction:
                self.db.rollback()
        finally:
            self._connection.__exit__(exc_type, exc, traceback)
