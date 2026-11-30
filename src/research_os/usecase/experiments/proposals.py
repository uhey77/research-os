"""実行仕様の候補のユースケースをまとめた窓口。承認と実行はOS隔離が揃うまで無効。

段階3で Injector から各ユースケースを直接受け取る形にしたら、この窓口は消す。
"""

from research_os.infrastructures.sqlite.experiment_repository import SqliteProposalQueryRepository
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWorkFactory
from research_os.usecase.experiments.check_proposal import CheckProposal
from research_os.usecase.experiments.register_proposal import RegisterProposal


class Proposals:
    def __init__(self, store):
        self.queries = SqliteProposalQueryRepository(store)
        self._register = RegisterProposal(SqliteUnitOfWorkFactory(store))
        self._check = CheckProposal(self.queries)

    def register(self, path):
        return self._register.execute(path)

    def list(self):
        return [proposal.to_dict() for proposal in self.queries.find_all()]

    def check(self, project, experiment, revision):
        return self._check.execute(project, experiment, revision)
