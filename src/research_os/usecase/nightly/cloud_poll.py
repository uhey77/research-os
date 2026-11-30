"""受付APIを定期取得し、今夜の夜間ジョブを1件実行する。"""

from datetime import datetime
from urllib.parse import urlencode

from injector import inject

from research_os.domain.models import task_refs
from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.nightly_job.spec import timestamp
from research_os.domain.models.nightly_job.status import ACTIVE
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import identifier
from research_os.domain.services.bridge_journal import IBridgeJournal
from research_os.domain.services.intake_api import IIntakeApi
from research_os.usecase.daily import slack_daily
from research_os.usecase.nightly.cloud_bridge import RunCloudJob

MAX_PAGES = 10


class PollCloudJobs:
    """受付APIを1回確認し、今夜の夜間ジョブを最大1件実行する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        jobs: INightlyJobQueryRepository,
        run_cloud: RunCloudJob,
        intake: IIntakeApi,
        journal: IBridgeJournal,
    ):
        self.intake = intake
        self.journal = journal
        self.store = store
        self.jobs = jobs
        self.run_cloud = run_cloud

    def execute(
        self,
        config_path,
        *,
        executable="codex",
        subscription_only_confirmed=False,
        run_experiments=False,
        publish=False,
        client=None,
        clock=None,
    ):
        """At most one job per invocation; never accumulate yesterday's work.

        Slack Dailyの「登録」で入れたTaskだけを実行する。別経路で登録されたTaskは取得しない。
        """
        store = self.store
        config = self.intake.configuration(config_path)
        client = client or self.intake.connect(config.base_url)
        if not subscription_only_confirmed:
            raise ResearchError("--subscription-only-confirmedが必要です")
        journal = self.journal
        # Probe ownership before deciding an interrupted worker needs reconciliation.
        with self.journal.exclusive():
            pending = journal.unsettled()
            known = journal.job_ids()
            if pending:
                job_id = pending[0]["job_id"]
            else:
                job_id = None
                if any(j.status in ACTIVE for j in self.jobs.find_all()):
                    return {
                        "status": "BLOCKED",
                        "detail": "ローカルの実行中・未照合ジョブがあります",
                    }
        if pending:
            # run holds the same exclusive lock again; a concurrently active worker is not quarantined.
            return self.run_cloud.execute(
                job_id,
                config_path,
                executable=executable,
                subscription_only_confirmed=True,
                run_experiments=run_experiments,
                publish=publish,
                client=client,
            )
        current = clock() if clock else datetime.now().timestamp()
        today = datetime.fromtimestamp(current, JST).date().isoformat()
        candidates, skipped, unregistered = [], 0, 0
        if len(config.projects) > 16:
            raise ResearchError("定期取得の許可projectは16件以内です")
        for project in sorted(config.projects):
            cursor = ""
            for _ in range(MAX_PAGES):
                response = client.request(
                    "jobs?" + urlencode({"project_id": project, "after": cursor})
                )
                rows = response.get("jobs")
                following = response.get("next_cursor")
                if not isinstance(rows, list) or len(rows) > 50:
                    raise ResearchError("ジョブ一覧の応答が不正です")
                for row in rows:
                    if not isinstance(row, dict) or not isinstance(row.get("spec"), dict):
                        raise ResearchError("ジョブ一覧の形式が不正です")
                    cloud_spec = row["spec"]
                    if cloud_spec.get("project_id") != project:
                        raise ResearchError("一覧のprojectが不正です")
                    spec = task_refs.validate_reference(cloud_spec)
                    if row.get("status") != "PENDING" or row.get("cancel_requested") is not False:
                        continue
                    if spec["job_id"] in known:
                        continue
                    if spec["scheduled_date"] != today or timestamp(spec["deadline"]) <= current:
                        skipped += 1
                        continue
                    if not slack_daily.registered_in_daily(store, spec):
                        unregistered += 1
                        continue
                    if timestamp(spec["not_before"]) <= current:
                        candidates.append(spec)
                if following is None:
                    break
                identifier(following, "next_cursor")
                if following <= cursor:
                    raise ResearchError("一覧のページカーソルが進んでいません")
                cursor = following
            else:
                raise ResearchError("一覧の上限を超えました。古いジョブの整理が必要です")
        if not candidates:
            return {
                "status": "IDLE",
                "skipped_outside_today_or_expired": skipped,
                "skipped_not_registered_in_daily": unregistered,
            }
        selected = min(candidates, key=lambda spec: (timestamp(spec["not_before"]), spec["job_id"]))
        handoff_time = clock() if clock else datetime.now().timestamp()
        if (
            selected["scheduled_date"]
            != datetime.fromtimestamp(handoff_time, JST).date().isoformat()
        ):
            return {"status": "IDLE", "detail": "一覧取得中にJST予定日を過ぎました"}
        # run rereads the Task and checks its revision and deadline before acquiring ownership.
        return self.run_cloud.execute(
            selected["job_id"],
            config_path,
            executable=executable,
            subscription_only_confirmed=True,
            run_experiments=run_experiments,
            publish=publish,
            client=client,
            expected_spec=selected,
        )
