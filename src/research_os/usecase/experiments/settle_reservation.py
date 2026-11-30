"""実行の結果で時間予約を閉じる。予約がなければ何もしない。"""


class SettleReservation:
    def __init__(self, uow):
        self.uow = uow

    def execute(self, spec_hash, status):
        with self.uow() as uow:
            reservation = uow.reservations.find_by_spec_hash_or_none(spec_hash)
            if reservation is not None:
                reservation.settle(status)
                uow.reservations.update(reservation)
            uow.commit()
