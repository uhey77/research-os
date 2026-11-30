"""SlackのIncoming Webhookへ、送信待ちを1件だけ投稿する。POSTは自動で繰り返さない。"""

import json

from injector import inject

from research_os.domain.models.delivery.repository import IDestinationBindingQueryRepository
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.slack_webhook import ISlackWebhook
from research_os.usecase.delivery.acknowledge_webhook import AcknowledgeWebhook
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.finish_delivery import FinishDelivery


class SendToSlack:
    @inject
    def __init__(
        self,
        bindings: IDestinationBindingQueryRepository,
        claim: ClaimDelivery,
        finish: FinishDelivery,
        acknowledge: AcknowledgeWebhook,
        webhook: ISlackWebhook,
    ):
        self.webhook = webhook
        self.bindings = bindings
        self.claim = claim
        self.finish = finish
        self.acknowledge = acknowledge

    def execute(self, destination, *, event_id=None, notion_url=None):
        url = self.webhook.read_url(destination)
        binding = self.bindings.find_config(destination)
        if not binding:
            raise ResearchError("送信先の登録がありません")
        config = json.loads(binding)
        self.webhook.validate(url, config["team_id"])
        event = self.claim.execute(destination, event_id=event_id)
        if event is None:
            return {"sent": False, "reason": "送信可能なPENDINGなし"}
        payload = self.webhook.message(event)
        if notion_url:
            payload["text"] += "\nNotion: " + notion_url
        body = canonical(payload).encode()
        outcome, detail, delay = self.webhook.post(url, body)
        detail += "; request_sha256=" + digest(body)
        if outcome == "SUCCEEDED":
            result = self.acknowledge.execute(event["event_id"], event["attempt_token"], detail)
        else:
            result = self.finish.execute(
                event["event_id"], event["attempt_token"], outcome, detail=detail, retry_after=delay
            )
        return {
            "event_id": event["event_id"],
            "status": result["status"],
            "external_id": result["external_id"],
        }
