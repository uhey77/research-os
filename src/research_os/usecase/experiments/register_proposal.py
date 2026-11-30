from pathlib import Path

from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.experiment.proposal import ExperimentProposal
from research_os.domain.models.experiment.spec import validate
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import parse_json
from research_os.domain.services.experiment_sources import IExperimentSources


class RegisterProposal:
    """実行仕様を候補として登録する。同じ実験ID・revisionの仕様は差し替えられない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory, sources: IExperimentSources):
        self.sources = sources
        self.uow = uow

    def execute(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        checks = self.sources.verify(spec)
        proposal = ExperimentProposal.from_spec(spec, now())
        with self.uow() as uow:
            registered = uow.proposals.find_by_key(*proposal.key)
            proposal.ensure_unchanged(registered)
            if registered is None:
                uow.proposals.create(proposal)
            uow.commit()
        return {
            "created": registered is None,
            "spec_hash": proposal.spec_hash,
            "status": "READY_FOR_APPROVAL",
            "checks": checks,
            "executable": False,
        }
