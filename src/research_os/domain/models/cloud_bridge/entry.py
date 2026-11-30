"""受付APIとの接続台帳の1件。夜間ジョブの取得可否の判定に使う。"""

from pydantic import BaseModel, ConfigDict


class BridgeEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: str
    phase: str
