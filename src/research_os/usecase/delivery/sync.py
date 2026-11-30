"""Prepare connected Notion delivery and gate Slack on its matching receipt."""

import json
from uuid import UUID

from injector import inject

from research_os.controllers.container import build_container
from research_os.domain.models.delivery.repository import (
    IDeliveryQueryService,
    IDestinationBindingQueryRepository,
)
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import canonical
from research_os.domain.services.reports import supports_sync
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.notion import notion_http
from research_os.infrastructures.slack.slack import webhook_secret_path
from research_os.usecase.delivery.deliver_to_notion import DeliverToNotion
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.send_to_slack import SendToSlack


def immediate_config(store):
    """登録直後同期の設定。未設定、または研究ページ未指定の旧形式ならNone。"""
    path = store.root / "immediate-sync.json"
    if not path.exists():
        return None
    config = json.loads(path.read_text())
    return config if "research_page_id" in config else None


class PrepareSync:
    """Idempotent local preparation; Notion writes are performed by the connector."""

    @inject
    def __init__(
        self,
        store: IStateStore,
        export: ExportToNotion,
        enqueue: EnqueueDelivery,
        deliveries: IDeliveryQueryService,
    ):
        self.store = store
        self.export = export
        self.enqueue = enqueue
        self.deliveries = deliveries

    def execute(self, notion_destination, data_source_id, research_page_id, slack_destination):
        latest = {}
        for record in self.store.records():
            if not supports_sync(record):
                continue
            spec = record["spec"]
            key = (spec["project_id"], spec["experiment_id"])
            if key not in latest or latest[key]["spec"]["revision"] < spec["revision"]:
                latest[key] = record
        result = []
        for (project, experiment), record in sorted(latest.items()):
            self.store.verify(record)
            exported = self.export.execute(
                project, experiment, notion_destination, data_source_id, research_page_id
            )
            item = next(
                e for e in self.deliveries.find_all() if e["event_id"] == exported["event_id"]
            )
            action = "NOTION_DELIVERY_REQUIRED"
            slack_id = None
            if item["status"] == "SUCCEEDED":
                if not item["external_id"]:
                    raise ResearchError("Notionの保存確認済みページIDがありません")
                slack = self.enqueue.execute(project, experiment, slack_destination)
                if slack["snapshot_hash"] != item["snapshot_hash"]:
                    raise ResearchError("同期準備中に結果が変更されました。再準備してください")
                slack_id = slack["event_id"]
                action = "DONE" if slack["status"] == "SUCCEEDED" else "SLACK_DELIVERY_REQUIRED"
                if slack["status"] not in {"PENDING", "SUCCEEDED"}:
                    action = "NEEDS_RECONCILIATION"
            elif item["status"] != "PENDING":
                action = "NEEDS_RECONCILIATION"
            result.append(
                {
                    "project_id": project,
                    "experiment_id": experiment,
                    "revision": record["spec"]["revision"],
                    "action": action,
                    "notion_event_id": item["event_id"],
                    "slack_event_id": slack_id,
                    "notion_page_id": item["external_id"],
                    "notion_export": exported if action == "NOTION_DELIVERY_REQUIRED" else None,
                }
            )
        return result


class NotifySlack:
    """Send exactly the requested event only after the same snapshot reached Notion."""

    @inject
    def __init__(self, deliveries: IDeliveryQueryService, send: SendToSlack):
        self.deliveries = deliveries
        self.send = send

    def execute(self, slack_event_id, notion_destination):
        events = self.deliveries.find_all()
        slack = next((e for e in events if e["event_id"] == slack_event_id), None)
        if not slack or not slack["destination"].startswith("slack:"):
            raise ResearchError("Slackの配送イベントがありません")
        notion = next(
            (
                e
                for e in events
                if e["destination"] == notion_destination
                and e["project_id"] == slack["project_id"]
                and e["experiment_id"] == slack["experiment_id"]
                and e["revision"] == slack["revision"]
                and e["snapshot_hash"] == slack["snapshot_hash"]
                and e["status"] == "SUCCEEDED"
            ),
            None,
        )
        if not notion or not notion_destination.startswith("notion:"):
            raise ResearchError("同じ結果のNotion保存が未確認のため通知しません")
        try:
            page_id = UUID(notion["external_id"]).hex
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchError("NotionページIDが不正です") from exc
        return self.send.execute(
            slack["destination"],
            event_id=slack_event_id,
            notion_url="https://www.notion.so/" + page_id,
        )


class ConfigureImmediateSync:
    """取り込み直後の同期（Notion保存→Slack通知）を有効にする。接続先を先に確かめる。"""

    @inject
    def __init__(self, store: IStateStore, bindings: IDestinationBindingQueryRepository):
        self.store = store
        self.bindings = bindings

    def execute(self, notion_destination, data_source_id, research_page_id, slack_destination):
        store = self.store
        source = str(UUID(data_source_id))
        research = str(UUID(research_page_id))
        client = notion_http.client_for(store)
        client.call("GET", f"data_sources/{source}")
        client.call("GET", f"pages/{research}")
        if not webhook_secret_path(store, slack_destination).exists():
            raise ResearchError("SlackのWebhookを先に設定してください")
        binding = self.bindings.find_config(notion_destination)
        expected = {"service": "notion", "data_source_id": source, "research_page_id": research}
        if not binding or json.loads(binding) != expected:
            raise ResearchError("Notionの登録済み送信先と一致しません")
        config = {
            "notion_destination": notion_destination,
            "data_source_id": source,
            "research_page_id": research,
            "slack_destination": slack_destination,
        }
        atomic_write(store.root / "immediate-sync.json", canonical(config).encode())
        return {"enabled": True, **config}


class SyncAfterImport:
    """取り込み直後に、Notionへ保存し、保存を確かめてからSlackへ通知する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        deliver: DeliverToNotion,
        enqueue: EnqueueDelivery,
        notify: NotifySlack,
    ):
        self.store = store
        self.deliver = deliver
        self.enqueue = enqueue
        self.notify = notify

    def execute(self, record, attachment=None):
        config = immediate_config(self.store)
        if config is None:
            return {"status": "NOT_CONFIGURED"}
        if not supports_sync(record):
            return {"status": "UNSUPPORTED_FORMAT"}
        spec = record["spec"]
        result = self.deliver.execute(
            spec["project_id"],
            spec["experiment_id"],
            config["notion_destination"],
            config["data_source_id"],
            config["research_page_id"],
            attachment=attachment,
        )
        if result["status"] != "SUCCEEDED":
            return {"status": "NOTION_PENDING", "delivery_status": result["status"]}
        slack = self.enqueue.execute(
            spec["project_id"], spec["experiment_id"], config["slack_destination"]
        )
        if slack["snapshot_hash"] != record["snapshot_hash"]:
            raise ResearchError("同期中に新しい版が登録されました。最新結果で再度同期してください")
        if slack["status"] == "SUCCEEDED":
            return {"status": "DONE"}
        sent = self.notify.execute(slack["event_id"], config["notion_destination"])
        return {
            "status": "DONE" if sent.get("status") == "SUCCEEDED" else "SLACK_PENDING",
            "slack": sent,
        }


def after_import(store, record, attachment=None):
    """まだクラスになっていない日次の処理（daily.build）から呼ぶための、一時的な入口。

    daily を依存を受け取るクラスにしたら消す。それまでは組み立ての場所から
    SyncAfterImport を取り出して呼ぶ（usecase から controllers への参照は既知の違反として扱う）。
    """
    return build_container(store).get(SyncAfterImport).execute(record, attachment)
