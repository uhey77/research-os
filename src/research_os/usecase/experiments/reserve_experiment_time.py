from injector import inject

from research_os.domain.models.clock import now
from research_os.domain.models.experiment.reservation import RESERVED, Reservation
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class ReserveExperimentTime:
    """自動実験の時間を、その日の上限の範囲で予約する。同じ仕様は二度予約しない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory):
        self.uow = uow

    def execute(self, *, spec_hash, day, seconds, daily_seconds):
        with self.uow() as uow:
            reservations = uow.reservations
            uow.reservations.create(
                Reservation.reserve(
                    spec_hash=spec_hash,
                    day=day,
                    seconds=seconds,
                    daily_seconds=daily_seconds,
                    used=reservations.used_seconds(day),
                    has_open=reservations.exists_with_status(RESERVED),
                    has_same_spec=reservations.exists_with_spec_hash(spec_hash),
                    now=now(),
                )
            )
            uow.commit()
