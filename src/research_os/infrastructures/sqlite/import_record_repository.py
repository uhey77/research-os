"""取り込み済みの記録（historical_imports）の SQLite リポジトリ。"""

import json

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.historical_import.repository import IImportRecordRepository


class SqliteImportRecordRepository(IImportRecordRepository):
    def __init__(self, db, store):
        self.db = db
        self.store = store

    def find_latest(self, project_id, experiment_id):
        row = self.db.execute(
            "SELECT record_json FROM historical_imports WHERE project_id=? "
            "AND experiment_id=? ORDER BY revision DESC LIMIT 1",
            (project_id, experiment_id),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def find_by_revision(self, project_id, experiment_id, revision):
        row = self.db.execute(
            "SELECT record_json FROM historical_imports WHERE project_id=? "
            "AND experiment_id=? AND revision=?",
            (project_id, experiment_id, revision),
        ).fetchone()
        if row is None:
            raise ResearchError("配送対象の取り込み記録がありません")
        return json.loads(row[0])

    def latest_revision(self, project_id, experiment_id):
        return self.db.execute(
            "SELECT MAX(revision) FROM historical_imports WHERE project_id=? AND experiment_id=?",
            (project_id, experiment_id),
        ).fetchone()[0]

    def verify(self, record):
        self.store.verify(record)
