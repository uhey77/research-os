"""DailyをNotionへ保存する。"""

from uuid import UUID

from injector import inject

from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.state_store import IStateStore
from research_os.domain.services.nightly_branch import INightlyBranch
from research_os.usecase.daily.daily import DAILY_PROJECT
from research_os.usecase.delivery.deliver_to_notion import DeliverToNotion
from research_os.usecase.delivery.sync import immediate_config
from research_os.usecase.nightly.codex_runner import ReportNightlyJob


class PublishDailyToNotion:
    @inject
    def __init__(
        self,
        store: IStateStore,
        report: ReportNightlyJob,
        deliver: DeliverToNotion,
        deliveries: IDeliveryQueryService,
        branch: INightlyBranch,
    ):
        self.branch = branch
        self.store = store
        self.report = report
        self.deliver = deliver
        self.deliveries = deliveries

    def execute(self, job_id):
        """夜間ジョブの最終状態でDailyを作り直し、Notionへ保存してページURLを返す。"""
        store = self.store
        config = immediate_config(store)
        if config is None:
            return None
        job = self.report.execute(job_id, refresh=True)
        saved = job["result"]["daily"]
        result = self.deliver.execute(
            DAILY_PROJECT,
            saved["experiment_id"],
            config["notion_destination"],
            config["data_source_id"],
            config["research_page_id"],
            # 夜間Codexの実装レポートHTMLがあればDailyページに添付する。
            attachment=self.branch.saved_report(job["result"].get("directory")),
        )
        if result["status"] != "SUCCEEDED":
            return None
        event = next(e for e in self.deliveries.find_all() if e["event_id"] == result["event_id"])
        return "https://www.notion.so/" + UUID(event["external_id"]).hex
