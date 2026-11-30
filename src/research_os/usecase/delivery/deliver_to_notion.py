"""取り込み記録をNotionのページへ保存し、保存内容を読み戻して照合する。

途中で止まった配送は自動で繰り返さない。送信先と照合が必要な UNKNOWN にする。
"""

from uuid import UUID

from injector import inject

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.state_store import IStateStore
from research_os.infrastructures.notion import notion_http
from research_os.usecase.delivery.claim_delivery import ClaimDelivery
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.finish_delivery import FinishDelivery


class DeliverToNotion:
    @inject
    def __init__(
        self,
        store: IStateStore,
        export: ExportToNotion,
        claim: ClaimDelivery,
        finish: FinishDelivery,
    ):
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
        client = client or notion_http.client_for(store)
        schema = client.call("GET", f"data_sources/{source}")["properties"]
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
            # 同じ実験のページは台帳の外部IDで特定する（Notion側に照合用の項目は持たない）。
            page = None
            if event["target_external_id"]:
                page = client.call("GET", f"pages/{UUID(event['target_external_id'])}")
                if str(UUID(page["parent"]["data_source_id"])) != source or page.get("in_trash"):
                    raise ResearchError("Notionページの保存先または削除状態が一致しません")
            props = notion_http.properties(
                exported["request"]["pages"][0]["properties"], schema, initial=page is None
            )
            attached, note = notion_http.upload_attachment(client, attachment)
            children = notion_http.report_blocks(record, attached or note)
            if page is None:
                page = client.call(
                    "POST",
                    "pages",
                    {
                        "parent": {"type": "data_source_id", "data_source_id": source},
                        "properties": props,
                        "children": [notion_http.DIVIDER],
                    },
                )
            page_id = str(UUID(page["id"]))
            # 自動レポート部分だけを最新版に置き換える。区切り線より下には触れない。
            notion_http.replace_report(store, client, page_id, children)
            client.call("PATCH", f"pages/{page_id}", {"properties": props})
            saved = client.call("GET", f"pages/{page_id}")
            if str(UUID(saved["parent"]["data_source_id"])) != source:
                raise ResearchError("Notionの保存先が一致しません")
            for name, wanted in props.items():
                if notion_http.scalar(saved["properties"][name]) != notion_http.scalar(wanted):
                    raise ResearchError("Notionの保存内容が一致しません: " + name)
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
