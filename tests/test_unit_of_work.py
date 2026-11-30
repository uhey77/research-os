"""SQLite の Unit of Work：commit した変更だけが残る。"""

import tempfile
import unittest
from pathlib import Path

from research_os.domain.models.nightly_job.job import NightlyJob
from research_os.infrastructures.sqlite.nightly_job_repository import (
    SqliteNightlyJobQueryRepository,
)
from research_os.infrastructures.sqlite.store import Store
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWork
from test_nightly_job_domain import spec


class UnitOfWorkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "state")
        self.queries = SqliteNightlyJobQueryRepository(self.store)

    def test_commit_persists_job_and_events(self):
        with SqliteUnitOfWork(self.store) as uow:
            uow.nightly_jobs.create(NightlyJob.register(spec()))
            uow.commit()
        self.assertEqual(self.queries.find_by_id("night-001").status, "PENDING")
        with self.store.connection() as db:
            events = db.execute("SELECT status FROM nightly_events").fetchall()
        self.assertEqual([row[0] for row in events], ["PENDING"])

    def test_exception_rolls_back(self):
        with self.assertRaises(RuntimeError), SqliteUnitOfWork(self.store) as uow:
            uow.nightly_jobs.create(NightlyJob.register(spec()))
            raise RuntimeError("途中で失敗")
        self.assertEqual(self.queries.find_all(), [])

    def test_leaving_without_commit_rolls_back(self):
        with SqliteUnitOfWork(self.store) as uow:
            uow.nightly_jobs.create(NightlyJob.register(spec()))
        self.assertEqual(self.queries.find_all(), [])


if __name__ == "__main__":
    unittest.main()
