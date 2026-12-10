from research_os.domain.models.delivery.status import BLOCKING


def select_next_delivery(pending, *, deliveries, now, event_id=None):
    """pending は登録順。送れるものがなければ None。"""
    for delivery in pending:
        if delivery.claimable(now=now, event_id=event_id) and not deliveries.exists_with_status(
            delivery.key, BLOCKING
        ):
            return delivery
    return None
