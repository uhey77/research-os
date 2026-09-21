"""Local delivery ledger. Transport adapters must be added before external use."""

import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .store import now
from .validation import ResearchError, canonical, digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS destination_bindings (
    destination TEXT PRIMARY KEY,
    config_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id TEXT PRIMARY KEY,
    destination TEXT NOT NULL,
    project_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    snapshot_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('PENDING','IN_FLIGHT','SUCCEEDED','FAILED','UNKNOWN','SUPERSEDED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    external_id TEXT,
    attempt_token TEXT,
    lease_until TEXT,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(destination, project_id, experiment_id, revision),
    FOREIGN KEY(project_id, experiment_id, revision)
        REFERENCES historical_imports(project_id, experiment_id, revision)
);
CREATE TABLE IF NOT EXISTS delivery_attempts (
    token TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES outbox(event_id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS external_objects (
    destination TEXT NOT NULL,
    project_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(destination, project_id, experiment_id)
);
"""


def _time_after(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ResearchError("待機秒数は0以上の整数を指定してください")
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def _required(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ResearchError(f"{label}が必要です")


def quarantine_restored_deliveries(db):
    """A backup cannot establish what was delivered after it was captured."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='outbox'"
    ).fetchone():
        return
    timestamp = now()
    for (event_id,) in db.execute(
        "SELECT event_id FROM outbox WHERE status IN ('PENDING','FAILED','IN_FLIGHT')"
    ).fetchall():
        token = str(uuid4())
        db.execute(
            "UPDATE delivery_attempts SET outcome='UNKNOWN',finished_at=?,detail=? "
            "WHERE event_id=? AND outcome IS NULL",
            (timestamp, "復元時点では送信結果不明", event_id),
        )
        db.execute(
            "INSERT INTO delivery_attempts VALUES (?,?,?,?,?,?)",
            (
                token,
                event_id,
                timestamp,
                timestamp,
                "UNKNOWN",
                "バックアップ復元。元の送信処理を停止し、配送先との照合が必要",
            ),
        )
        db.execute(
            "UPDATE outbox SET status='UNKNOWN',attempt_token=?,lease_until=NULL,updated_at=? "
            "WHERE event_id=?",
            (token, timestamp, event_id),
        )


class Outbox:
    def __init__(self, store):
        self.store = store

    def enqueue(self, project_id, experiment_id, destination):
        """Explicitly queue the latest verified import for a stable destination alias."""
        if not re.fullmatch(r"(?:notion|slack):[A-Za-z0-9_-]{1,64}", destination):
            raise ResearchError("配送先は notion:名前 または slack:名前 を指定してください")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT record_json FROM historical_imports WHERE project_id=? "
                "AND experiment_id=? ORDER BY revision DESC LIMIT 1",
                (project_id, experiment_id),
            ).fetchone()
            if row is None:
                raise ResearchError("指定した取り込み記録がありません")
            record = json.loads(row[0])
            self.store.verify(record)
            revision = record["spec"]["revision"]
            key = (destination, project_id, experiment_id)
            existing = db.execute(
                "SELECT event_id FROM outbox WHERE destination=? AND project_id=? "
                "AND experiment_id=? AND revision=?",
                (*key, revision),
            ).fetchone()
            if existing:
                return self._get(db, existing[0])
            # Store a portable snapshot, without local paths or raw evidence.
            summary = json.loads(canonical(record["summary"]))
            for run in summary.get("runs", []):
                run.pop("source_path", None)
            payload = {
                "format_version": 1,
                "project_id": project_id,
                "experiment_id": experiment_id,
                "revision": revision,
                "snapshot_hash": record["snapshot_hash"],
                "record_type": record["record_type"],
                "approval_reference": None,
                "question": record["spec"]["question"],
                "evaluation": record["spec"]["evaluation"],
                "summary": summary,
                "imported_at": record["imported_at"],
            }
            event_id = digest(canonical([*key, revision, record["snapshot_hash"]]).encode())
            payload["event_id"] = event_id
            timestamp = now()
            db.execute(
                "UPDATE outbox SET status='SUPERSEDED', updated_at=? "
                "WHERE destination=? AND project_id=? AND experiment_id=? "
                "AND revision<? AND status IN ('PENDING','FAILED')",
                (timestamp, *key, revision),
            )
            db.execute(
                "INSERT INTO outbox (event_id,destination,project_id,experiment_id,revision,"
                "snapshot_hash,payload_json,status,available_at,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,'PENDING',?,?,?)",
                (
                    event_id,
                    *key,
                    revision,
                    record["snapshot_hash"],
                    canonical(payload),
                    timestamp,
                    timestamp,
                    timestamp,
                ),
            )
            db.commit()
            return self._get(db, event_id)

    def _get(self, db, event_id):
        row = db.execute("SELECT * FROM outbox WHERE event_id=?", (event_id,)).fetchone()
        if row is None:
            raise ResearchError("送信イベントがありません")
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        result["history"] = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM delivery_attempts WHERE event_id=? ORDER BY started_at, token",
                (event_id,),
            )
        ]
        mapping = db.execute(
            "SELECT external_id FROM external_objects WHERE destination=? "
            "AND project_id=? AND experiment_id=?",
            (row["destination"], row["project_id"], row["experiment_id"]),
        ).fetchone()
        result["target_external_id"] = mapping[0] if mapping else None
        return result

    def list(self):
        with self.store.connection() as db:
            return [
                self._get(db, r[0])
                for r in db.execute(
                    "SELECT event_id FROM outbox ORDER BY created_at, event_id"
                ).fetchall()
            ]

    def claim(self, destination, lease_seconds=300, *, event_id=None):
        """Claim one item atomically; only transport adapters should use this API.

        An expired lease never permits resending. The old sender must be stopped
        and the external result reconciled before resolving UNKNOWN.
        """
        lease_until = _time_after(lease_seconds)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._recover(db)
            timestamp = now()
            # A newly imported revision also invalidates queued older snapshots.
            db.execute(
                "UPDATE outbox SET status='SUPERSEDED', updated_at=? "
                "WHERE status IN ('PENDING','FAILED') AND EXISTS "
                "(SELECT 1 FROM historical_imports h WHERE h.project_id=outbox.project_id "
                "AND h.experiment_id=outbox.experiment_id AND h.revision>outbox.revision)",
                (timestamp,),
            )
            row = db.execute(
                "SELECT o.* FROM outbox o WHERE o.destination=? AND o.status='PENDING' "
                "AND o.available_at<=? AND (? IS NULL OR o.event_id=?) "
                "AND NOT EXISTS (SELECT 1 FROM outbox b "
                "WHERE b.destination=o.destination AND b.project_id=o.project_id "
                "AND b.experiment_id=o.experiment_id AND b.status IN ('IN_FLIGHT','UNKNOWN')) "
                "ORDER BY o.created_at, o.event_id LIMIT 1",
                (destination, timestamp, event_id, event_id),
            ).fetchone()
            if row is None:
                db.commit()
                return None
            record = json.loads(
                db.execute(
                    "SELECT record_json FROM historical_imports WHERE project_id=? "
                    "AND experiment_id=? AND revision=?",
                    (row["project_id"], row["experiment_id"], row["revision"]),
                ).fetchone()[0]
            )
            self.store.verify(record)
            token = str(uuid4())
            db.execute(
                "UPDATE outbox SET status='IN_FLIGHT', attempts=attempts+1, attempt_token=?, "
                "lease_until=?, updated_at=? WHERE event_id=?",
                (token, lease_until, timestamp, row["event_id"]),
            )
            db.execute(
                "INSERT INTO delivery_attempts(token,event_id,started_at) VALUES (?,?,?)",
                (token, row["event_id"], timestamp),
            )
            db.commit()
            return self._get(db, row["event_id"])

    def _recover(self, db):
        timestamp = now()
        rows = db.execute(
            "SELECT event_id,attempt_token FROM outbox WHERE status='IN_FLIGHT' AND lease_until<=?",
            (timestamp,),
        ).fetchall()
        for row in rows:
            db.execute(
                "UPDATE outbox SET status='UNKNOWN', updated_at=? WHERE event_id=?",
                (timestamp, row["event_id"]),
            )
            db.execute(
                "UPDATE delivery_attempts SET outcome='UNKNOWN',finished_at=?,detail=? "
                "WHERE token=?",
                (timestamp, "配送中断または期限切れ。送信先で照合が必要", row["attempt_token"]),
            )
        return len(rows)

    def recover(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            count = self._recover(db)
            db.commit()
            return {"unknown": count}

    def finish(self, event_id, token, outcome, *, external_id=None, detail="", retry_after=0):
        """FAILED means confirmed non-delivery; ambiguous errors must be UNKNOWN."""
        if outcome not in {"SUCCEEDED", "FAILED", "UNKNOWN"}:
            raise ResearchError("不正な配送結果です")
        available_at = _time_after(retry_after)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, event_id)
            if row["status"] != "IN_FLIGHT" or row["attempt_token"] != token:
                raise ResearchError("現在の配送試行と一致しません。照合してください")
            self._finish(db, row, outcome, external_id, detail, available_at)
            db.commit()
            return self._get(db, event_id)

    def acknowledge_webhook(self, event_id, token, detail):
        """Slack HTTP acknowledgement does not supply a message identifier."""
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, event_id)
            if (
                not row["destination"].startswith("slack:")
                or row["status"] != "IN_FLIGHT"
                or row["attempt_token"] != token
            ):
                raise ResearchError("現在のSlack配送試行と一致しません")
            timestamp = now()
            db.execute(
                "UPDATE outbox SET status='SUCCEEDED',lease_until=NULL,updated_at=? "
                "WHERE event_id=?",
                (timestamp, event_id),
            )
            db.execute(
                "UPDATE delivery_attempts SET outcome='SUCCEEDED',finished_at=?,detail=? "
                "WHERE token=?",
                (
                    timestamp,
                    canonical(
                        {"note": detail, "receipt_type": "slack_webhook_ack", "external_id": None}
                    ),
                    token,
                ),
            )
            db.commit()
            return self._get(db, event_id)

    def _finish(self, db, row, outcome, external_id, detail, available_at):
        timestamp = now()
        if outcome == "SUCCEEDED":
            _required(external_id, "確認済みの外部ID")
            # Notion has one stable page per experiment; Slack IDs identify each message.
            if (
                row["destination"].startswith("notion:")
                and row["target_external_id"]
                and row["target_external_id"] != external_id
            ):
                raise ResearchError("既存のNotionページIDと一致しません")
            db.execute(
                "INSERT INTO external_objects VALUES (?,?,?,?,?) "
                "ON CONFLICT(destination,project_id,experiment_id) DO UPDATE SET "
                "external_id=excluded.external_id,updated_at=excluded.updated_at",
                (
                    row["destination"],
                    row["project_id"],
                    row["experiment_id"],
                    external_id,
                    timestamp,
                ),
            )
        db.execute(
            "UPDATE outbox SET status=?,lease_until=NULL,available_at=?,updated_at=?,external_id=? "
            "WHERE event_id=?",
            (
                outcome,
                available_at,
                timestamp,
                external_id if outcome == "SUCCEEDED" else None,
                row["event_id"],
            ),
        )
        db.execute(
            "UPDATE delivery_attempts SET outcome=?,finished_at=?,detail=? WHERE token=?",
            (
                outcome,
                timestamp,
                canonical({"note": detail, "external_id": external_id}),
                row["attempt_token"],
            ),
        )

    def retry(self, event_id):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, event_id)
            if row["status"] != "FAILED":
                raise ResearchError("再試行できるのは未配送が確認されたFAILEDだけです")
            latest = db.execute(
                "SELECT MAX(revision) FROM historical_imports WHERE project_id=? AND experiment_id=?",
                (row["project_id"], row["experiment_id"]),
            ).fetchone()[0]
            status = "SUPERSEDED" if latest > row["revision"] else "PENDING"
            db.execute(
                "UPDATE outbox SET status=?,updated_at=? WHERE event_id=?",
                (status, now(), event_id),
            )
            db.commit()
            return self._get(db, event_id)

    def resolve(self, event_id, outcome, note, external_id=None):
        """Caller attests sender stopped and external delivery was reconciled."""
        _required(note, "照合の根拠（旧送信処理の停止確認を含む）")
        if outcome not in {"SUCCEEDED", "FAILED"}:
            raise ResearchError("照合結果はSUCCEEDEDまたはFAILEDを指定してください")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, event_id)
            if row["status"] != "UNKNOWN":
                raise ResearchError("照合できるのはUNKNOWNだけです")
            # Preserve the original unknown outcome alongside the reconciliation.
            detail = canonical({"previous": row["history"][-1], "reconciliation": note})
            self._finish(db, row, outcome, external_id, detail, row["available_at"])
            db.commit()
            return self._get(db, event_id)
