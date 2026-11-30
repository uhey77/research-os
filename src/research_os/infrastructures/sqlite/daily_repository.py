"""Slack Dailyの台帳（slack_inbox・slack_messages・slack_proposals・slack_morning_reports・slack_pull_requests）。"""

from research_os.domain.models.clock import now
from research_os.domain.models.daily.repository import IDailyQueryRepository, IDailyRepository


class SqliteDailyRepository(IDailyRepository):
    def __init__(self, db):
        self.db = db

    def add_message(self, ts, thread, user_id, text, channel_id):
        return (
            self.db.execute(
                "INSERT OR IGNORE INTO slack_inbox (ts, thread_ts, user_id, text, status,"
                " created_at, updated_at, channel_id) VALUES (?,?,?,?,'PENDING',?,?,?)",
                (ts, thread, user_id, text, now(), now(), channel_id),
            ).rowcount
            == 1
        )

    def finish_message(self, ts, status, detail):
        self.db.execute(
            "UPDATE slack_inbox SET status=?, detail=?, updated_at=? WHERE ts=?",
            (status, detail, now(), ts),
        )

    def remember(self, ts, thread, role, text):
        self.db.execute(
            "INSERT OR IGNORE INTO slack_messages VALUES (?,?,?,?,?)",
            (ts, thread, role, text, now()),
        )

    def propose(self, thread, body_json):
        self.db.execute(
            "UPDATE slack_proposals SET status='SUPERSEDED', updated_at=? "
            "WHERE thread_ts=? AND status='PROPOSED'",
            (now(), thread),
        )
        self.db.execute(
            "INSERT INTO slack_proposals (thread_ts, body_json, status, created_at, updated_at)"
            " VALUES (?,?,'PROPOSED',?,?)",
            (thread, body_json, now(), now()),
        )

    def mark_pushed(self, proposal_id, task_id, revision, commit):
        self.db.execute(
            "UPDATE slack_proposals SET status='PUSHED', task_id=?, task_revision=?, "
            "commit_sha=?, updated_at=? WHERE proposal_id=?",
            (task_id, revision, commit, now(), proposal_id),
        )

    def mark_registered(self, proposal_id, job_id):
        self.db.execute(
            "UPDATE slack_proposals SET status='REGISTERED', job_id=?, updated_at=? "
            "WHERE proposal_id=?",
            (job_id, now(), proposal_id),
        )

    def record_morning(self, project_id, day, ts, job_id):
        self.db.execute(
            "INSERT OR IGNORE INTO slack_morning_reports VALUES (?,?,?,?,?)",
            (project_id, day, ts, job_id, now()),
        )

    def record_pull_request(self, job_id, branch, commit, url):
        self.db.execute(
            "INSERT OR IGNORE INTO slack_pull_requests VALUES (?,?,?,?,?)",
            (job_id, branch, commit, url, now()),
        )

    def adopt_legacy(self, channel_id, project_id):
        self.db.execute("UPDATE slack_inbox SET channel_id=? WHERE channel_id=''", (channel_id,))
        self.db.execute(
            "UPDATE OR IGNORE slack_morning_reports SET project_id=? WHERE project_id=''",
            (project_id,),
        )
        self.db.execute("DELETE FROM slack_morning_reports WHERE project_id=''")


class SqliteDailyQueryRepository(IDailyQueryRepository):
    def __init__(self, store):
        self.store = store

    def pending(self, channel_id):
        with self.store.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM slack_inbox WHERE status='PENDING' AND channel_id=? ORDER BY ts",
                    (channel_id,),
                )
            ]

    def history(self, thread):
        with self.store.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT role, text FROM slack_messages WHERE thread_ts=? ORDER BY ts",
                    (thread,),
                )
            ]

    def latest_proposal(self, thread):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM slack_proposals WHERE thread_ts=? AND status IN "
                "('PROPOSED','PUSHED','REGISTERED') ORDER BY proposal_id DESC LIMIT 1",
                (thread,),
            ).fetchone()
        return dict(row) if row else None

    def morning_posted(self, project_id, day):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT 1 FROM slack_morning_reports WHERE project_id=? AND day=?",
                (project_id, day),
            ).fetchone()
        return row is not None

    def find_pull_request(self, job_id=None):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT job_id, branch, commit_sha, url FROM slack_pull_requests "
                + ("WHERE job_id=? " if job_id else "")
                + "ORDER BY created_at DESC, job_id DESC LIMIT 1",
                (job_id,) if job_id else (),
            ).fetchone()
        return dict(zip(("job_id", "branch", "commit", "url"), row, strict=True)) if row else None

    def registered(self, spec):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT 1 FROM slack_proposals WHERE status='REGISTERED' AND job_id=? AND task_id=? "
                "AND task_revision=? AND commit_sha=?",
                (spec["job_id"], spec["task_id"], spec["task_revision"], spec["code_commit"]),
            ).fetchone()
        return row is not None
