from pydantic import BaseModel, ConfigDict


class BridgeEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: str
    phase: str
