"""受付APIとの接続台帳（cloud_bridge）の SQLite リポジトリ。夜間ジョブの取得判定に使う部分。"""

from research_os.domain.models.cloud_bridge.entry import BridgeEntry
from research_os.domain.models.cloud_bridge.repository import ICloudBridgeRepository


class SqliteCloudBridgeRepository(ICloudBridgeRepository):
    def __init__(self, db):
        self.db = db

    def find_unsettled_or_job(self, job_id):
        rows = self.db.execute(
            "SELECT job_id,phase FROM cloud_bridge WHERE phase<>'ACK' OR job_id=?", (job_id,)
        ).fetchall()
        return [BridgeEntry(job_id=row["job_id"], phase=row["phase"]) for row in rows]
