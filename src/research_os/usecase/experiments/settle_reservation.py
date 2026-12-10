from injector import inject

from research_os.domain.models.unit_of_work import IUnitOfWorkFactory


class SettleReservation:
    """実行の結果で時間予約を閉じる。予約がなければ何もしない。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory):
        self.uow = uow

    def execute(self, spec_hash, status):
        with self.uow() as uow:
            reservation = uow.reservations.find_by_spec_hash_or_none(spec_hash)
            if reservation is not None:
                reservation.settle(status)
                uow.reservations.update(reservation)
            uow.commit()
