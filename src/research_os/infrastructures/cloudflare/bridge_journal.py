"""受付APIとの接続の永続記録と排他ロック。"""

import fcntl
import json
from contextlib import contextmanager
from uuid import uuid4

from research_os.domain.models.clock import now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical
from research_os.domain.services.bridge_journal import IBridgeJournal


class Journal(IBridgeJournal):
    def __init__(self, store):
        self.store = store
        with store.connection():
            pass  # 台帳ファイルを作成してから権限を所有者のみに絞る
        (store.root / "state.sqlite3").chmod(0o600)

    def get(self, job_id):
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM cloud_bridge WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def unsettled(self):
        """完了受領（ACK）前の接続。古い順。"""
        with self.store.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM cloud_bridge WHERE phase<>'ACK' ORDER BY updated_at,job_id"
                )
            ]

    def job_ids(self):
        with self.store.connection() as db:
            return {row[0] for row in db.execute("SELECT job_id FROM cloud_bridge")}

    def reserve(self, job_id, base_url, spec):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM cloud_bridge WHERE phase<>'ACK'").fetchone():
                raise ResearchError("未照合または未送信のクラウド接続ジョブがあります")
            db.execute(
                "INSERT INTO cloud_bridge(job_id,base_url,spec_json,claim_id,phase,updated_at) "
                "VALUES (?,?,?,?,'RESERVED',?)",
                (job_id, base_url, canonical(spec), str(uuid4()), now()),
            )
            db.commit()

    def save(self, job_id, phase, *, token=None, receipt=None, evidence=None, detail=""):
        with self.store.connection() as db:
            db.execute(
                "UPDATE cloud_bridge SET phase=?,attempt_token=COALESCE(?,attempt_token),"
                "receipt_json=COALESCE(?,receipt_json),evidence_json=COALESCE(?,evidence_json),"
                "detail=?,updated_at=? WHERE job_id=?",
                (
                    phase,
                    token,
                    canonical(receipt) if receipt else None,
                    canonical(evidence) if evidence else None,
                    detail,
                    now(),
                    job_id,
                ),
            )
            db.commit()

    def exclusive(self):
        return exclusive(self.store)

    def public(self, job_id):
        row = self.get(job_id)
        if row is None:
            raise ResearchError("接続台帳にジョブがありません")
        return {
            "job_id": job_id,
            "status": row["phase"],
            "detail": row["detail"],
            "local_outcome": json.loads(row["receipt_json"])["outcome"]
            if row["receipt_json"]
            else None,
        }


@contextmanager
def exclusive(store):
    store.root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (store.root / "cloud-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ResearchError("別のクラウド接続処理が動作中です") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
