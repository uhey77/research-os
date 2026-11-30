"""夜間ジョブの SQLite リポジトリ（nightly_jobs・nightly_events）。"""

import json

from research_os.domain.models.clock import now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.job import RESTORED_DETAIL, NightlyJob
from research_os.domain.models.nightly_job.repository import (
    INightlyJobQueryRepository,
    INightlyJobRepository,
)
from research_os.domain.models.validation import canonical


def quarantine_restored_jobs(db):
    db.execute(
        "UPDATE nightly_jobs SET status='UNKNOWN', lease_until=NULL, detail=?, updated_at=? "
        "WHERE status IN ('PENDING','CLAIMED','RUNNING','REPORT_PENDING','HELD')",
        (RESTORED_DETAIL, now()),
    )


def _decode(row):
    if row is None:
        return None
    value = dict(row)
    value["spec"] = json.loads(value.pop("spec_json"))
    value["result"] = json.loads(value.pop("result_json"))
    return NightlyJob(**value)


def _require(job):
    if job is None:
        raise ResearchError("夜間ジョブがありません")
    return job


def _placeholders(values):
    return ",".join("?" for _ in values)


class SqliteNightlyJobRepository(INightlyJobRepository):
    def __init__(self, db):
        self.db = db

    def find_by_id(self, job_id):
        return _require(self.find_by_id_or_none(job_id))

    def find_by_id_or_none(self, job_id):
        return _decode(
            self.db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
        )

    def find_by_id_or_slot(self, job_id, project_id, scheduled_date, kind):
        return _decode(
            self.db.execute(
                "SELECT * FROM nightly_jobs WHERE job_id=? OR (project_id=? AND scheduled_date=? AND kind=?)",
                (job_id, project_id, scheduled_date, kind),
            ).fetchone()
        )

    def find_by_statuses(self, statuses):
        values = sorted(statuses)
        rows = self.db.execute(
            f"SELECT * FROM nightly_jobs WHERE status IN ({_placeholders(values)})", values
        ).fetchall()
        return [_decode(row) for row in rows]

    def exists_with_status(self, statuses):
        values = sorted(statuses)
        return (
            self.db.execute(
                f"SELECT 1 FROM nightly_jobs WHERE status IN ({_placeholders(values)})", values
            ).fetchone()
            is not None
        )

    def create(self, job):
        self.db.execute(
            "INSERT INTO nightly_jobs(job_id,project_id,scheduled_date,kind,spec_json,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                job.job_id,
                job.project_id,
                job.scheduled_date,
                job.kind,
                canonical(job.spec),
                str(job.status),
                now(),
                now(),
            ),
        )
        self._write_events(job)

    def update(self, job):
        # 呼び出し元が同じトランザクションで読んだ行を書き戻す。変えていない列は同じ値になる。
        self.db.execute(
            "UPDATE nightly_jobs SET spec_json=?,status=?,attempt_token=?,lease_until=?,"
            "cancel_requested=?,detail=?,result_json=?,updated_at=? WHERE job_id=?",
            (
                canonical(job.spec),
                str(job.status),
                job.attempt_token,
                job.lease_until,
                int(job.cancel_requested),
                job.detail,
                canonical(job.result),
                now(),
                job.job_id,
            ),
        )
        self._write_events(job)

    def _write_events(self, job):
        for status, detail in job.pull_events():
            self.db.execute(
                "INSERT INTO nightly_events(job_id,observed_at,status,detail) VALUES (?,?,?,?)",
                (job.job_id, now(), status, detail),
            )


class SqliteNightlyJobQueryRepository(INightlyJobQueryRepository):
    def __init__(self, store):
        self.store = store

    def find_by_id(self, job_id):
        with self.store.connection() as db:
            return _require(
                _decode(
                    db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
                )
            )

    def find_all(self):
        with self.store.connection() as db:
            return [
                _decode(row)
                for row in db.execute("SELECT * FROM nightly_jobs ORDER BY created_at, job_id")
            ]
