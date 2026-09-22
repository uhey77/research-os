"""Versioned local night jobs. Expired ownership never authorizes another run."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from .store import now
from .validation import ResearchError, canonical, identifier, parse_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS nightly_jobs (
 job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, scheduled_date TEXT NOT NULL,
 kind TEXT NOT NULL, spec_json TEXT NOT NULL, status TEXT NOT NULL,
 attempt_token TEXT, lease_until REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
 detail TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(project_id, scheduled_date, kind)
);
CREATE TABLE IF NOT EXISTS nightly_events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
 observed_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
);
"""
ACTIVE = {"CLAIMED", "RUNNING", "REPORT_PENDING", "UNKNOWN"}


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.timestamp()
    except (TypeError, ValueError, OverflowError) as exc:
        raise ResearchError("日時はタイムゾーン付きISO 8601で指定してください") from exc


def validate(spec):
    fields = {
        "schema_version",
        "job_id",
        "project_id",
        "scheduled_date",
        "kind",
        "task_id",
        "task_revision",
        "objective",
        "rationale",
        "acceptance_criteria",
        "not_before",
        "deadline",
        "weekly",
        "repository",
        "code_commit",
    }
    if (
        not isinstance(spec, dict)
        or set(spec) != fields
        or type(spec["schema_version"]) is not int
        or spec["schema_version"] != 1
    ):
        raise ResearchError("夜間ジョブは定義済みのschema_version 1の全項目が必要です")
    for key in ("job_id", "project_id", "task_id"):
        identifier(spec[key], key)
    if type(spec["task_revision"]) is not int or spec["task_revision"] < 1:
        raise ResearchError("task_revisionは1以上の整数です")
    for key in ("objective", "rationale", "acceptance_criteria"):
        if not isinstance(spec[key], str) or not spec[key].strip() or len(spec[key]) > 12000:
            raise ResearchError(f"{key}は1〜12000文字です")
    if spec["kind"] != "nightly" or type(spec["weekly"]) is not bool:
        raise ResearchError("kindはnightly、weeklyは真偽値です")
    try:
        day = date.fromisoformat(spec["scheduled_date"])
        if day.isoformat() != spec["scheduled_date"]:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ResearchError("scheduled_dateはYYYY-MM-DDです") from exc
    start, end = timestamp(spec["not_before"]), timestamp(spec["deadline"])
    if end <= start or datetime.fromtimestamp(start, ZoneInfo("Asia/Tokyo")).date() != day:
        raise ResearchError("予定日は開始日時のJST日付、期限は開始より後にしてください")
    if not isinstance(spec["code_commit"], str) or not re.fullmatch(
        r"[0-9a-f]{40}", spec["code_commit"]
    ):
        raise ResearchError("code_commitは完全なcommit SHAです")
    if not isinstance(spec["repository"], str) or not Path(spec["repository"]).is_absolute():
        raise ResearchError("repositoryは絶対パスです")
    return dict(spec)


def quarantine_restored_jobs(db):
    db.executescript(SCHEMA)
    db.execute(
        "UPDATE nightly_jobs SET status='UNKNOWN', lease_until=NULL, detail=?, updated_at=? "
        "WHERE status IN ('PENDING','CLAIMED','RUNNING','REPORT_PENDING','HELD')",
        ("バックアップ復元。元のMac・Codex・実験を照合してください", now()),
    )


class NightlyJobs:
    def __init__(self, store, *, clock=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC).timestamp())
        with store.connection() as db:
            db.executescript(SCHEMA)

    @staticmethod
    def _decode(row):
        if row is None:
            raise ResearchError("夜間ジョブがありません")
        value = dict(row)
        value["spec"] = json.loads(value.pop("spec_json"))
        value["result"] = json.loads(value.pop("result_json"))
        value["cancel_requested"] = bool(value["cancel_requested"])
        return value

    def list(self):
        with self.store.connection() as db:
            return [
                self._decode(r)
                for r in db.execute("SELECT * FROM nightly_jobs ORDER BY created_at, job_id")
            ]

    def get(self, job_id):
        with self.store.connection() as db:
            return self._decode(
                db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
            )

    @staticmethod
    def _event(db, job_id, status, detail):
        db.execute(
            "INSERT INTO nightly_events(job_id,observed_at,status,detail) VALUES (?,?,?,?)",
            (job_id, now(), status, detail),
        )

    def register(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM nightly_jobs WHERE job_id=? OR (project_id=? AND scheduled_date=? AND kind=?)",
                (spec["job_id"], spec["project_id"], spec["scheduled_date"], spec["kind"]),
            ).fetchone()
            if row:
                if self._decode(row)["spec"] != spec:
                    raise ResearchError(
                        "同じ夜間枠は登録済みです。待機中の訂正はreviseを使ってください"
                    )
            else:
                db.execute(
                    "INSERT INTO nightly_jobs(job_id,project_id,scheduled_date,kind,spec_json,status,created_at,updated_at) VALUES (?,?,?,?,?,'PENDING',?,?)",
                    (
                        spec["job_id"],
                        spec["project_id"],
                        spec["scheduled_date"],
                        spec["kind"],
                        canonical(spec),
                        now(),
                        now(),
                    ),
                )
                self._event(db, spec["job_id"], "PENDING", canonical(spec))
            db.commit()
        return self.get(spec["job_id"])

    def revise(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._decode(
                db.execute(
                    "SELECT * FROM nightly_jobs WHERE job_id=?", (spec["job_id"],)
                ).fetchone()
            )
            previous = job["spec"]
            if (
                job["status"] != "PENDING"
                or any(
                    spec[k] != previous[k]
                    for k in ("project_id", "scheduled_date", "kind", "task_id", "repository")
                )
                or spec["task_revision"] <= previous["task_revision"]
            ):
                raise ResearchError(
                    "待機中の同じTaskのみ、revisionを増やして訂正できます。実行中は取消して照合してください"
                )
            db.execute(
                "UPDATE nightly_jobs SET spec_json=?,updated_at=? WHERE job_id=?",
                (canonical(spec), now(), spec["job_id"]),
            )
            self._event(db, spec["job_id"], "PENDING", canonical(spec))
            db.commit()
        return self.get(spec["job_id"])

    def claim(self, job_id, *, cloud_reserved=False):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._decode(
                db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
            )
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_bridge'"
            ).fetchone():
                rows = db.execute(
                    "SELECT job_id,phase FROM cloud_bridge WHERE phase<>'ACK' OR job_id=?",
                    (job_id,),
                ).fetchall()
                if rows and not (
                    cloud_reserved
                    and len(rows) == 1
                    and rows[0]["job_id"] == job_id
                    and rows[0]["phase"] == "RESERVED"
                ):
                    raise ResearchError(
                        "クラウド管理ジョブまたは未照合の接続があります。nightly cloud-runを使用してください"
                    )
            spec = job["spec"]
            if job["status"] != "PENDING":
                raise ResearchError("待機中のジョブだけ取得できます。自動再実行はしません")
            if self.clock() < timestamp(spec["not_before"]):
                raise ResearchError("開始日時より前です")
            if self.clock() >= timestamp(spec["deadline"]):
                db.execute(
                    "UPDATE nightly_jobs SET status='HELD',detail='開始前に期限超過',updated_at=? WHERE job_id=?",
                    (now(), job_id),
                )
                self._event(db, job_id, "HELD", "開始前に期限超過")
            else:
                if db.execute(
                    "SELECT 1 FROM nightly_jobs WHERE status IN ('CLAIMED','RUNNING','REPORT_PENDING','UNKNOWN')"
                ).fetchone():
                    raise ResearchError("実行中・報告待ち・未照合の夜間ジョブがあります")
                db.execute(
                    "UPDATE nightly_jobs SET status='CLAIMED',attempt_token=?,lease_until=?,updated_at=? WHERE job_id=?",
                    (uuid4().hex, self.clock() + 60, now(), job_id),
                )
                self._event(db, job_id, "CLAIMED", "ローカルランナーが取得")
            db.commit()
        return self.get(job_id)

    def update(self, job_id, token, status, detail, result=None):
        transitions = {
            "CLAIMED": {"RUNNING", "HELD", "FAILED", "CANCELLED", "UNKNOWN"},
            "RUNNING": {"RUNNING", "REPORT_PENDING", "HELD", "FAILED", "CANCELLED", "UNKNOWN"},
            "REPORT_PENDING": {"COMPLETED", "CANCELLED", "UNKNOWN"},
        }
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._decode(
                db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
            )
            if (
                not token
                or token != job["attempt_token"]
                or status not in transitions.get(job["status"], set())
            ):
                raise ResearchError("古い試行トークンまたは不正な状態遷移です")
            if job["cancel_requested"] and status in {"RUNNING", "REPORT_PENDING", "COMPLETED"}:
                raise ResearchError("取消要求済みです")
            db.execute(
                "UPDATE nightly_jobs SET status=?,detail=?,result_json=?,updated_at=?,lease_until=? WHERE job_id=?",
                (
                    status,
                    detail,
                    canonical(result if result is not None else job["result"]),
                    now(),
                    self.clock() + 60 if status in {"CLAIMED", "RUNNING"} else None,
                    job_id,
                ),
            )
            self._event(db, job_id, status, detail)
            db.commit()
        return self.get(job_id)

    def heartbeat(self, job_id, token):
        with self.store.connection() as db:
            updated = db.execute(
                "UPDATE nightly_jobs SET lease_until=?,updated_at=? WHERE job_id=? AND attempt_token=? AND status IN ('CLAIMED','RUNNING')",
                (self.clock() + 60, now(), job_id, token),
            )
            if updated.rowcount != 1:
                raise ResearchError("試行の所有権を失いました")
            db.commit()

    def cancel(self, job_id):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._decode(
                db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
            )
            if job["status"] in {"PENDING", "HELD", "REPORT_PENDING"}:
                status = "CANCELLED"
            else:
                status = job["status"]
            db.execute(
                "UPDATE nightly_jobs SET cancel_requested=1,status=?,updated_at=? WHERE job_id=?",
                (status, now(), job_id),
            )
            self._event(db, job_id, status, "取消要求。稼働中の停止確認はランナーが行う")
            db.commit()
        return self.get(job_id)

    def recover(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT job_id FROM nightly_jobs WHERE status IN ('CLAIMED','RUNNING') AND lease_until<=?",
                (self.clock(),),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE nightly_jobs SET status='UNKNOWN',detail=?,updated_at=? WHERE job_id=?",
                    ("lease失効。旧プロセスと実験を照合するまで再実行禁止", now(), row[0]),
                )
                self._event(db, row[0], "UNKNOWN", "lease失効")
            db.commit()
        return self.list()

    def resolve(self, job_id, note):
        if not isinstance(note, str) or not note.strip():
            raise ResearchError("旧Codex・子プロセス・Dockerの停止と成果物の照合根拠が必要です")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "UPDATE nightly_jobs SET status='FAILED',detail=?,updated_at=? WHERE job_id=? AND status='UNKNOWN'",
                (note, now(), job_id),
            )
            if row.rowcount != 1:
                raise ResearchError("UNKNOWNのジョブだけ照合できます")
            self._event(db, job_id, "FAILED", note)
            db.commit()
        return self.get(job_id)

    def save_report(self, job_id, expected_status, daily_result):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._decode(
                db.execute("SELECT * FROM nightly_jobs WHERE job_id=?", (job_id,)).fetchone()
            )
            if job["status"] != expected_status or expected_status not in {
                "COMPLETED",
                "FAILED",
                "HELD",
                "CANCELLED",
            }:
                raise ResearchError("報告中にジョブの状態が変わりました")
            result = job["result"]
            result["daily"] = daily_result
            db.execute(
                "UPDATE nightly_jobs SET result_json=?,updated_at=? WHERE job_id=?",
                (canonical(result), now(), job_id),
            )
            db.commit()
        return self.get(job_id)
