from injector import inject

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.proposal import BLOCKERS
from research_os.domain.models.experiment.repository import IProposalQueryRepository
from research_os.domain.services.experiment_sources import IExperimentSources


class CheckProposal:
    """登録済みの実行仕様を読み直して照合する。本人承認とOS隔離が揃うまで実行できない。"""

    @inject
    def __init__(self, queries: IProposalQueryRepository, sources: IExperimentSources):
        self.sources = sources
        self.queries = queries

    def execute(self, project, experiment, revision):
        proposal = next(
            (p for p in self.queries.find_all() if p.key == (project, experiment, revision)),
            None,
        )
        if proposal is None:
            raise ResearchError("指定した実行仕様がありません")
        spec = proposal.verified_spec()
        checks = self.sources.verify(spec)
        return {
            "spec_hash": proposal.spec_hash,
            "spec": spec,
            "checks": checks,
            "executable": False,
            "status": "BLOCKED",
            "blockers": list(BLOCKERS),
            "planned_runs": len(spec["runs"]),
        }
