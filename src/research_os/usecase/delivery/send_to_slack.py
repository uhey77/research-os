"""SlackのIncoming Webhookへ、送信待ちを1件だけ投稿する。POSTは自動で繰り返さない。"""

import json

from injector import inject

from research_os.domain.models.delivery.repository import IDestinationBindingQueryRepository
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import canonical, digest
from research_os.infrastructures.config import credentials
from research_os.infrastructures.slack import slack
from research_os.usecase.delivery.acknowledge_webhook import AcknowledgeWebhook
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.finish_delivery import FinishDelivery


class SendToSlack:
    @inject
    def __init__(
        self,
        store: IStateStore,
        bindings: IDestinationBindingQueryRepository,
        claim: ClaimDelivery,
        finish: FinishDelivery,
        acknowledge: AcknowledgeWebhook,
    ):
        self.store = store
        self.bindings = bindings
        self.claim = claim
        self.finish = finish
        self.acknowledge = acknowledge

    def execute(self, destination, *, event_id=None, notion_url=None):
        url = credentials.read_secret(
            slack.webhook_secret_path(self.store, destination),
            label="Webhookファイル",
            missing="Webhook未設定です。slack configureを実行してください",
        )
        binding = self.bindings.find_config(destination)
        if not binding:
            raise ResearchError("送信先の登録がありません")
        config = json.loads(binding)
        slack.validate_webhook(url, config["team_id"])
        event = self.claim.execute(destination, event_id=event_id)
        if event is None:
            return {"sent": False, "reason": "送信可能なPENDINGなし"}
        payload = slack.message(event)
        if notion_url:
            payload["text"] += "\nNotion: " + notion_url
        body = canonical(payload).encode()
        # テストが slack.post を差し替えるため、モジュール経由で呼ぶ
        outcome, detail, delay = slack.post(url, body)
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
