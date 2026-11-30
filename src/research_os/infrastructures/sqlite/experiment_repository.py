"""実験の SQLite リポジトリ（execution_attempts・execution_events・experiment_proposals・autonomy_reservations）。"""

from research_os.domain.models.clock import now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.execution import RESTORED_DETAIL, ExecutionAttempt
from research_os.domain.models.experiment.proposal import ExperimentProposal
from research_os.domain.models.experiment.repository import (
    IExecutionAttemptQueryRepository,
    IExecutionAttemptRepository,
    IProposalQueryRepository,
    IProposalRepository,
    IReservationQueryRepository,
    IReservationRepository,
)
from research_os.domain.models.experiment.reservation import Reservation


def quarantine_restored_runs(db):
    db.execute(
        "UPDATE execution_attempts SET status='UNKNOWN', detail=? WHERE status IN ('STARTING','RUNNING')",
        (RESTORED_DETAIL,),
    )


def _placeholders(values):
    return ",".join("?" for _ in values)


class SqliteExecutionAttemptRepository(IExecutionAttemptRepository):
    def __init__(self, db):
        self.db = db

    def find_by_id(self, attempt_id):
        row = self.db.execute(
            "SELECT * FROM execution_attempts WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        if row is None:
            raise ResearchError("実行の試行がありません")
        return ExecutionAttempt(**dict(row))

    def exists_with_status(self, statuses):
        values = sorted(statuses)
        return (
            self.db.execute(
                f"SELECT 1 FROM execution_attempts WHERE status IN ({_placeholders(values)})",
                values,
            ).fetchone()
            is not None
        )

    def exists_with_spec_hash(self, spec_hash):
        return (
            self.db.execute(
                "SELECT 1 FROM execution_attempts WHERE spec_hash=?", (spec_hash,)
            ).fetchone()
            is not None
        )

    def create(self, attempt):
        self.db.execute(
            "INSERT INTO execution_attempts VALUES (?,?,?,?,?,NULL,NULL,?)",
            (
                attempt.attempt_id,
                attempt.spec_hash,
                attempt.run_key,
                str(attempt.status),
                attempt.started_at,
                attempt.detail,
            ),
        )
        self._write_events(attempt)

    def update(self, attempt):
        self.db.execute(
            "UPDATE execution_attempts SET status=?,detail=?,exit_code=?,finished_at=? WHERE attempt_id=?",
            (
                str(attempt.status),
                attempt.detail,
                attempt.exit_code,
                attempt.finished_at,
                attempt.attempt_id,
            ),
        )
        self._write_events(attempt)

    def _write_events(self, attempt):
        for status, detail in attempt.pull_events():
            self.db.execute(
                "INSERT INTO execution_events(attempt_id,observed_at,status,detail) VALUES (?,?,?,?)",
                (attempt.attempt_id, now(), status, detail),
            )


class SqliteExecutionAttemptQueryRepository(IExecutionAttemptQueryRepository):
    def __init__(self, store):
        self.store = store

    def find_all(self):
        with self.store.connection() as db:
            return [
                ExecutionAttempt(**dict(row))
                for row in db.execute("SELECT * FROM execution_attempts ORDER BY started_at")
            ]


class SqliteProposalRepository(IProposalRepository):
    def __init__(self, db):
        self.db = db

    def find_by_key(self, project_id, experiment_id, revision):
        row = self.db.execute(
            "SELECT * FROM experiment_proposals WHERE project_id=? AND experiment_id=? AND revision=?",
            (project_id, experiment_id, revision),
        ).fetchone()
        return ExperimentProposal(**dict(row)) if row else None

    def create(self, proposal):
        self.db.execute(
            "INSERT INTO experiment_proposals VALUES (?,?,?,?,?,?)",
            (*proposal.key, proposal.spec_hash, proposal.spec_json, proposal.created_at),
        )


class SqliteProposalQueryRepository(IProposalQueryRepository):
    def __init__(self, store):
        self.store = store

    def find_all(self):
        with self.store.connection() as db:
            return [
                ExperimentProposal(**dict(row))
                for row in db.execute("SELECT * FROM experiment_proposals ORDER BY created_at")
            ]


class SqliteReservationRepository(IReservationRepository):
    def __init__(self, db):
        self.db = db

    def find_by_spec_hash_or_none(self, spec_hash):
        row = self.db.execute(
            "SELECT * FROM autonomy_reservations WHERE spec_hash=?", (spec_hash,)
        ).fetchone()
        return Reservation(**dict(row)) if row else None

    def exists_with_status(self, status):
        return (
            self.db.execute(
                "SELECT 1 FROM autonomy_reservations WHERE status=?", (status,)
            ).fetchone()
            is not None
        )

    def exists_with_spec_hash(self, spec_hash):
        return self.find_by_spec_hash_or_none(spec_hash) is not None

    def used_seconds(self, day):
        return self.db.execute(
            "SELECT COALESCE(SUM(seconds),0) FROM autonomy_reservations WHERE day=?", (day,)
        ).fetchone()[0]

    def create(self, reservation):
        self.db.execute(
            "INSERT INTO autonomy_reservations VALUES (?,?,?,?,?)",
            (
                reservation.spec_hash,
                reservation.day,
                reservation.seconds,
                reservation.status,
                reservation.created_at,
            ),
        )

    def update(self, reservation):
        self.db.execute(
            "UPDATE autonomy_reservations SET status=? WHERE spec_hash=?",
            (reservation.status, reservation.spec_hash),
        )


class SqliteReservationQueryRepository(IReservationQueryRepository):
    def __init__(self, store):
        self.store = store

    def find_all(self):
        with self.store.connection() as db:
            return [
                Reservation(**dict(row))
                for row in db.execute("SELECT * FROM autonomy_reservations ORDER BY created_at")
            ]
