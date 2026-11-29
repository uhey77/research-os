"""DailyをNotionへ保存する。"""

from uuid import UUID

from research_os.infrastructures.git import nightly_branch
from research_os.infrastructures.notion.notion_http import deliver
from research_os.infrastructures.sqlite.outbox import Outbox
from research_os.usecase.daily.daily import DAILY_PROJECT
from research_os.usecase.delivery.sync import immediate_config
from research_os.usecase.nightly import codex_runner


def notion_daily(store, job_id):
    """夜間ジョブの最終状態でDailyを作り直し、Notionへ保存してページURLを返す。"""
    config = immediate_config(store)
    if config is None:
        return None
    job = codex_runner.report(store, job_id, refresh=True)
    saved = job["result"]["daily"]
    result = deliver(
        store,
        DAILY_PROJECT,
        saved["experiment_id"],
        config["notion_destination"],
        config["data_source_id"],
        config["research_page_id"],
        # 夜間Codexの実装レポートHTMLがあればDailyページに添付する。
        attachment=nightly_branch.saved_report(job["result"].get("directory")),
    )
    if result["status"] != "SUCCEEDED":
        return None
    event = next(e for e in Outbox(store).list() if e["event_id"] == result["event_id"])
    return "https://www.notion.so/" + UUID(event["external_id"]).hex
