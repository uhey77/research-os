"""実行仕様の候補（experiment_proposals）。登録した仕様は変えない。"""

from pydantic import BaseModel, ConfigDict

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.spec import validate
from research_os.domain.models.validation import canonical, digest, parse_json

# 本人承認とOS隔離が揃うまで、どの仕様も実行できない理由。
BLOCKERS = (
    "本人承認経路とAgentのOS権限分離が未検証",
    "固定作業領域・入力隔離・ネットワーク遮断を行うRunnerが未接続",
)


class ExperimentProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str
    experiment_id: str
    revision: int
    spec_hash: str
    spec_json: str
    created_at: str

    @classmethod
    def from_spec(cls, spec, now):
        encoded = canonical(spec)
        return cls(
            project_id=spec["project_id"],
            experiment_id=spec["experiment_id"],
            revision=spec["revision"],
            spec_hash=digest(encoded.encode()),
            spec_json=encoded,
            created_at=now,
        )

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.project_id, self.experiment_id, self.revision)

    def ensure_unchanged(self, registered):
        """同じ実験ID・revisionで、仕様を差し替えようとしていないか。"""
        if registered is not None and registered.spec_hash != self.spec_hash:
            raise ResearchError(
                "同じ実験ID・revisionの仕様は変更できません。revisionを増やしてください"
            )

    def verified_spec(self):
        """保存した仕様を読み直し、ハッシュが登録時と同じことを確かめる。"""
        spec = validate(parse_json(self.spec_json))
        if digest(canonical(spec).encode()) != self.spec_hash:
            raise ResearchError("保存された実行仕様のハッシュが一致しません")
        return spec

    def to_dict(self):
        return self.model_dump()
