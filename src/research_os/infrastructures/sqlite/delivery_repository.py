"""配送の SQLite リポジトリ（outbox・delivery_attempts・external_objects）。"""

import json
from uuid import uuid4

from research_os.domain.models.clock import now
from research_os.domain.models.delivery.delivery import Delivery, DeliveryAttempt
from research_os.domain.models.delivery.repository import (
    IDeliveryQueryService,
    IDeliveryRepository,
    IDestinationBindingQueryRepository,
    IDestinationBindingRepository,
    IExternalObjectRepository,
)
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical


def quarantine_restored_deliveries(db):
    """A backup cannot establish what was delivered after it was captured."""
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


def _placeholders(values):
    return ",".join("?" for _ in values)


class SqliteDeliveryRepository(IDeliveryRepository):
    def __init__(self, db):
        self.db = db

    def _decode(self, row):
        if row is None:
            return None
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        value["history"] = [
            DeliveryAttempt(**dict(r))
            for r in self.db.execute(
                "SELECT * FROM delivery_attempts WHERE event_id=? ORDER BY started_at, token",
                (value["event_id"],),
            )
        ]
        return Delivery(**value)

    def _select(self, where, params):
        return [
            self._decode(row)
            for row in self.db.execute(f"SELECT * FROM outbox WHERE {where}", params).fetchall()
        ]

    def find_by_id(self, event_id):
        delivery = self._decode(
            self.db.execute("SELECT * FROM outbox WHERE event_id=?", (event_id,)).fetchone()
        )
        if delivery is None:
            raise ResearchError("送信イベントがありません")
        return delivery

    def find_by_revision(self, destination, project_id, experiment_id, revision):
        found = self._select(
            "destination=? AND project_id=? AND experiment_id=? AND revision=?",
            (destination, project_id, experiment_id, revision),
        )
        return found[0] if found else None

    def find_by_statuses(self, statuses):
        values = sorted(statuses)
        return self._select(f"status IN ({_placeholders(values)})", values)

    def find_older_revisions(self, destination, project_id, experiment_id, revision):
        return self._select(
            "destination=? AND project_id=? AND experiment_id=? AND revision<?",
            (destination, project_id, experiment_id, revision),
        )

    def find_pending(self, destination):
        return self._select(
            "destination=? AND status='PENDING' ORDER BY created_at, event_id", (destination,)
        )

    def exists_with_status(self, key, statuses):
        values = sorted(statuses)
        return (
            self.db.execute(
                "SELECT 1 FROM outbox WHERE destination=? AND project_id=? AND experiment_id=? "
                f"AND status IN ({_placeholders(values)})",
                (*key, *values),
            ).fetchone()
            is not None
        )

    def create(self, delivery):
        self.db.execute(
            "INSERT INTO outbox (event_id,destination,project_id,experiment_id,revision,"
            "snapshot_hash,payload_json,status,available_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                delivery.event_id,
                *delivery.key,
                delivery.revision,
                delivery.snapshot_hash,
                canonical(delivery.payload),
                str(delivery.status),
                delivery.available_at,
                delivery.created_at,
                delivery.updated_at,
            ),
        )
        self._write_history(delivery)

    def update(self, delivery):
        # 呼び出し元が同じトランザクションで読んだ行を書き戻す。変えていない列は同じ値になる。
        self.db.execute(
            "UPDATE outbox SET status=?,attempts=?,external_id=?,attempt_token=?,lease_until=?,"
            "available_at=?,updated_at=? WHERE event_id=?",
            (
                str(delivery.status),
                delivery.attempts,
                delivery.external_id,
                delivery.attempt_token,
                delivery.lease_until,
                delivery.available_at,
                delivery.updated_at,
                delivery.event_id,
            ),
        )
        self._write_history(delivery)

    def _write_history(self, delivery):
        for attempt in delivery.history:
            self.db.execute(
                "INSERT INTO delivery_attempts(token,event_id,started_at,finished_at,outcome,detail) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET "
                "finished_at=excluded.finished_at,outcome=excluded.outcome,detail=excluded.detail",
                (
                    attempt.token,
                    attempt.event_id,
                    attempt.started_at,
                    attempt.finished_at,
                    attempt.outcome,
                    attempt.detail,
                ),
            )


class SqliteExternalObjectRepository(IExternalObjectRepository):
    def __init__(self, db):
        self.db = db

    def find_external_id(self, destination, project_id, experiment_id):
        row = self.db.execute(
            "SELECT external_id FROM external_objects WHERE destination=? "
            "AND project_id=? AND experiment_id=?",
            (destination, project_id, experiment_id),
        ).fetchone()
        return row[0] if row else None

    def save(self, destination, project_id, experiment_id, external_id, now):
        self.db.execute(
            "INSERT INTO external_objects VALUES (?,?,?,?,?) "
            "ON CONFLICT(destination,project_id,experiment_id) DO UPDATE SET "
            "external_id=excluded.external_id,updated_at=excluded.updated_at",
            (destination, project_id, experiment_id, external_id, now),
        )


class SqliteDeliveryQueryService(IDeliveryQueryService):
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _get(db, event_id):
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

    def get(self, event_id):
        with self.store.connection() as db:
            return self._get(db, event_id)

    def find_all(self):
        with self.store.connection() as db:
            return [
                self._get(db, r[0])
                for r in db.execute(
                    "SELECT event_id FROM outbox ORDER BY created_at, event_id"
                ).fetchall()
            ]


def _find_binding(db, destination):
    row = db.execute(
        "SELECT config_json FROM destination_bindings WHERE destination=?", (destination,)
    ).fetchone()
    return row[0] if row else None


class SqliteDestinationBindingRepository(IDestinationBindingRepository):
    def __init__(self, db):
        self.db = db

    def find_config(self, destination):
        return _find_binding(self.db, destination)

    def add(self, destination, config):
        self.db.execute(
            "INSERT OR IGNORE INTO destination_bindings VALUES (?,?)", (destination, config)
        )


class SqliteDestinationBindingQueryRepository(IDestinationBindingQueryRepository):
    def __init__(self, store):
        self.store = store

    def find_config(self, destination):
        with self.store.connection() as db:
            return _find_binding(db, destination)
