"""状態DBの移行（Slack Dailyを1研究から複数研究へ）。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from research_os.infrastructures.sqlite.store import Store

LEGACY = """
CREATE TABLE nightly_jobs (
 job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, scheduled_date TEXT NOT NULL,
 kind TEXT NOT NULL, spec_json TEXT NOT NULL, status TEXT NOT NULL,
 attempt_token TEXT, lease_until REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
 detail TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE slack_inbox (
 ts TEXT PRIMARY KEY, thread_ts TEXT NOT NULL, user_id TEXT NOT NULL, text TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PENDING','DONE','FAILED')),
 detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE slack_morning_reports (
 day TEXT PRIMARY KEY, ts TEXT NOT NULL, job_id TEXT, created_at TEXT NOT NULL
);
INSERT INTO nightly_jobs (job_id, project_id, scheduled_date, kind, spec_json, status,
 created_at, updated_at) VALUES ('study-a-20990101', 'study-a', '2099-01-01', 'task', '{}',
 'COMPLETED', '', '');
INSERT INTO slack_inbox VALUES ('1.1', '1.1', 'U0', '旧', 'PENDING', '', '', '');
INSERT INTO slack_morning_reports VALUES ('2099-01-01', '1.0', 'study-a-20990101', '');
INSERT INTO slack_morning_reports VALUES ('2099-01-02', '2.0', NULL, '');
"""


class MigrationTests(unittest.TestCase):
    def test_single_study_tables_are_migrated_in_place(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = sqlite3.connect(root / "state.sqlite3")
            db.executescript(LEGACY)
            db.close()
            store = Store(root)
            with store.connection() as db:
                inbox = [dict(r) for r in db.execute("SELECT ts, channel_id FROM slack_inbox")]
                reports = [
                    tuple(r)
                    for r in db.execute(
                        "SELECT project_id, day, ts FROM slack_morning_reports ORDER BY day"
                    )
                ]
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
            self.assertEqual(inbox, [{"ts": "1.1", "channel_id": ""}])
            # 夜間ジョブが分かる行はそのprojectへ、分からない行は空文字（起動時に引き継ぐ）。
            self.assertEqual(reports, [("study-a", "2099-01-01", "1.0"), ("", "2099-01-02", "2.0")])
            self.assertNotIn("slack_morning_reports_legacy", tables)
            # 2回目以降の接続では何もしない。
            with store.connection() as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM slack_morning_reports").fetchone()[0], 2
                )


if __name__ == "__main__":
    unittest.main()
