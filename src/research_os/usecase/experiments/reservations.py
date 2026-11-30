"""自動実験の時間予約のユースケースをまとめた窓口。

段階3で Injector から各ユースケースを直接受け取る形にしたら、この窓口は消す。
"""

from research_os.infrastructures.sqlite.experiment_repository import (
    SqliteReservationQueryRepository,
)
from research_os.infrastructures.sqlite.unit_of_work import SqliteUnitOfWork
from research_os.usecase.experiments.reserve_experiment_time import ReserveExperimentTime
from research_os.usecase.experiments.settle_reservation import SettleReservation


class Reservations:
    def __init__(self, store):
        def uow():
            return SqliteUnitOfWork(store)

        self.queries = SqliteReservationQueryRepository(store)
        self._reserve = ReserveExperimentTime(uow)
        self._settle = SettleReservation(uow)

    def list(self):
        return [reservation.to_dict() for reservation in self.queries.find_all()]

    def reserve(self, *, spec_hash, day, seconds, daily_seconds):
        self._reserve.execute(
            spec_hash=spec_hash, day=day, seconds=seconds, daily_seconds=daily_seconds
        )

    def settle(self, spec_hash, status):
        self._settle.execute(spec_hash, status)
