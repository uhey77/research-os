"""次に送る配送を1件選ぶ。同じ送信先・実験で送信中・結果不明のものがあれば、その実験は送らない。"""

from research_os.domain.models.delivery.status import BLOCKING


def select_next_delivery(pending, *, deliveries, now, event_id=None):
    """pending は登録順。送れるものがなければ None。"""
    for delivery in pending:
        if delivery.claimable(now=now, event_id=event_id) and not deliveries.exists_with_status(
            delivery.key, BLOCKING
        ):
            return delivery
    return None
