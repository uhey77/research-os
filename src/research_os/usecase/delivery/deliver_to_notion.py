from uuid import UUID

from injector import inject

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.state_store import IStateStore
from research_os.domain.services.notion import INotion
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.finish_delivery import FinishDelivery


class DeliverToNotion:
    """取り込み記録をNotionのページへ保存し、保存内容を読み戻して照合する。

    途中で止まった配送は自動で繰り返さない。送信先と照合が必要な UNKNOWN にする。
    """

    @inject
    def __init__(
        self,
        store: IStateStore,
        export: ExportToNotion,
        claim: ClaimDelivery,
        finish: FinishDelivery,
        notion: INotion,
    ):
        self.notion = notion
        self.store = store
        self.export = export
        self.claim = claim
        self.finish = finish

    def execute(
        self, project, experiment, destination, source, research_page, client=None, attachment=None
    ):
        store = self.store
        source = str(UUID(source))
        exported = self.export.execute(project, experiment, destination, source, research_page)
        if exported["status"] == "SUCCEEDED":
            return {"status": "SUCCEEDED", "event_id": exported["event_id"]}
        client = client or self.notion.connect()
        schema = self.notion.schema(client, source)
        event = self.claim.execute(destination, lease_seconds=1800, event_id=exported["event_id"])
        if event is None:
            return {"status": "BLOCKED", "event_id": exported["event_id"]}
        try:
            record = next(
                r
                for r in store.records()
                if r["snapshot_hash"] == event["snapshot_hash"]
                and r["spec"]["project_id"] == project
                and r["spec"]["experiment_id"] == experiment
                and r["spec"]["revision"] == event["revision"]
            )
            store.verify(record)
            page_id = self.notion.save_page(
                client,
                source=source,
                schema=schema,
                exported_properties=exported["request"]["pages"][0]["properties"],
                existing_page_id=event["target_external_id"],
                record=record,
                attachment=attachment,
            )
            return self.finish.execute(
                event["event_id"],
                event["attempt_token"],
                "SUCCEEDED",
                external_id=page_id,
                detail="HTTP保存後、プロパティ・自動レポート全文・数値表を照合済み",
            )
        except ResearchError, KeyError, ValueError, TypeError, StopIteration:
            # どの段階でも書き込み済みの可能性がある。途中まで済んだ配送は自動で繰り返さない。
            return self.finish.execute(
                event["event_id"],
                event["attempt_token"],
                "UNKNOWN",
                detail="Notion同期が完了しませんでした。外部の版・本文と照合が必要です",
            )
