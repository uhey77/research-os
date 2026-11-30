"""配送（送信待ち）の状態。"""

from enum import StrEnum


class DeliveryStatus(StrEnum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    SUPERSEDED = "SUPERSEDED"


# 新しい版が登録されたら、未送信のまま置き換えてよい状態。
SUPERSEDABLE = frozenset({DeliveryStatus.PENDING, DeliveryStatus.FAILED})

# 同じ送信先・実験の次の配送を止める状態。送信中か、送信結果が不明。
BLOCKING = frozenset({DeliveryStatus.IN_FLIGHT, DeliveryStatus.UNKNOWN})

# 送信処理が報告できる結果。FAILED は未配送が確認できたときだけ。曖昧なら UNKNOWN。
OUTCOMES = frozenset({DeliveryStatus.SUCCEEDED, DeliveryStatus.FAILED, DeliveryStatus.UNKNOWN})

# 本人が送信先と照合して確定できる結果。
RESOLUTIONS = frozenset({DeliveryStatus.SUCCEEDED, DeliveryStatus.FAILED})
