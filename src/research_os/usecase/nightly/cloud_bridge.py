"""Single-job intake adapter. Durable start intent is never replayed as execution."""

import json
import threading
import time
from uuid import uuid4

from injector import inject

from research_os.domain.models import settings, task_refs
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.nightly_job.spec import timestamp
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import canonical, digest, identifier
from research_os.domain.services.bridge_journal import IBridgeJournal
from research_os.domain.services.file_writer import IFileWriter
from research_os.domain.services.intake_api import IIntakeApi
from research_os.domain.services.task_repository import ITaskRepository
from research_os.usecase.nightly.claim_nightly_job import ClaimNightlyJob
from research_os.usecase.nightly.codex_runner import ReportNightlyJob, RunNightlyJob
from research_os.usecase.nightly.quarantine_nightly_job import QuarantineNightlyJob
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob


def check_remote(
    response, spec, config: settings.BridgeConfig, *, status=None, token_required=False
):
    job = response.get("job")
    cloud_spec = task_refs.reference(spec)
    if (
        not isinstance(job, dict)
        or job.get("spec") != cloud_spec
        or job.get("owner") != config.mac_id
        or job.get("cancel_requested") is not False
        or (status is not None and job.get("status") != status)
        or type(job.get("lease_until")) not in {int, float}
        or job["lease_until"] <= time.time() * 1000 + 5000
    ):
        raise ResearchError("受付APIのTask・所有者・取消・有効期限を照合できません")
    if token_required:
        token = response.get("attempt_token")
        if (
            not isinstance(token, str)
            or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
        ):
            raise ResearchError("受付APIの試行トークンが不正です")
    return job


class Monitor:
    """Keep the cloud lease while clone/preflight/report block the main thread."""

    def __init__(self, client, job_id, token, spec, config: settings.BridgeConfig):
        self.client, self.job_id, self.token = client, job_id, token
        self.spec, self.config = spec, config
        self.stopped, self.failed = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.valid_until = 0.0
        self.wall_valid_until = 0.0

    def beat(self):
        sent = time.monotonic()
        response = self.client.request(
            f"jobs/{self.job_id}/heartbeat",
            {
                "attempt_token": self.token,
                "phase": "RUNNING",
            },
        )
        job = check_remote(response, self.spec, self.config, status="RUNNING")
        if response.get("stop_requested") is not False:
            raise ResearchError("取消要求または応答不正")
        self.wall_valid_until = job["lease_until"] / 1000 - 5
        self.valid_until = min(
            sent + 45, time.monotonic() + (job["lease_until"] / 1000 - time.time()) - 5
        )

    def _loop(self):
        while not self.stopped.wait(10):
            try:
                self.beat()
            except Exception:
                self.failed.set()
                return

    def cancelled(self):
        return (
            self.failed.is_set()
            or time.monotonic() >= self.valid_until
            or time.time() >= self.wall_valid_until
        )

    def start(self):
        self.beat()
        self.thread.start()

    def close(self):
        self.stopped.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=7)
        if self.thread.is_alive():
            self.failed.set()


def deliver(client, journal, row):
    receipt = json.loads(row["receipt_json"])
    evidence = row["evidence_json"]
    if not evidence or digest(evidence.encode()) != receipt["evidence_sha256"]:
        raise ResearchError("保存済み完了証拠のハッシュが一致しません")
    try:
        response = client.request(
            f"jobs/{row['job_id']}/finish",
            {
                "attempt_token": row["attempt_token"],
                "report": receipt,
            },
        )
        job = response.get("job", {})
        cloud_spec = task_refs.reference(json.loads(row["spec_json"]))
        if (
            response.get("recorded") is not True
            or job.get("completion") != receipt
            or job.get("spec") != cloud_spec
            or job.get("status") != receipt["outcome"]
        ):
            raise ResearchError("完了受領を照合できません")
    except ResearchError:
        return journal.public(row["job_id"])
    journal.save(
        row["job_id"],
        "UNKNOWN" if receipt["outcome"] == "UNKNOWN" else "ACK",
        detail="完了受領済み"
        if receipt["outcome"] != "UNKNOWN"
        else "クラウド・Mac両方の手動照合が必要",
    )
    return journal.public(row["job_id"])


class PublishNightlyDaily:
    """完了受領後にDailyをNotion・Slackへ配送する。失敗してもジョブ結果は変えない。"""

    @inject
    def __init__(self, jobs: INightlyJobQueryRepository, report: ReportNightlyJob):
        self.jobs = jobs
        self.report = report

    def execute(self, result):
        if result.get("status") != "ACK":
            return result
        job_id = result["job_id"]
        try:
            job = self.jobs.find_by_id(job_id).to_dict()
            if "daily" not in job["result"]:
                sync = {"status": "NO_DAILY"}
            else:
                # outboxが送信済みを記録するため、再呼出しでも二重投稿しない。
                published = self.report.execute(job_id, publish=True)
                sync = published["result"]["daily"]["sync"]
        except Exception as exc:  # 配送の失敗は朝のnightly report --publishで再送する
            sync = {"status": "ERROR", "detail": str(exc)[:300]}
        return {**result, "daily_sync": sync}


class RunCloudJob:
    """受付APIから受け取った1件の夜間ジョブを実行し、完了を報告する。開始の記録は再実行に使わない。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        jobs: INightlyJobQueryRepository,
        register: RegisterNightlyJob,
        claim: ClaimNightlyJob,
        quarantine: QuarantineNightlyJob,
        run_job: RunNightlyJob,
        report: ReportNightlyJob,
        publish_daily: PublishNightlyDaily,
        files: IFileWriter,
        tasks: ITaskRepository,
        intake: IIntakeApi,
        journal: IBridgeJournal,
    ):
        self.intake = intake
        self.journal = journal
        self.tasks = tasks
        self.files = files
        self.store = store
        self.jobs = jobs
        self.register = register
        self.claim = claim
        self.quarantine = quarantine
        self.run_job = run_job
        self.report = report
        self.publish_daily = publish_daily

    def execute(
        self,
        job_id,
        config_path,
        *,
        executable="codex",
        subscription_only_confirmed=False,
        run_experiments=False,
        publish=False,
        client=None,
        expected_spec=None,
    ):
        result = self._run(
            job_id,
            config_path,
            executable=executable,
            subscription_only_confirmed=subscription_only_confirmed,
            run_experiments=run_experiments,
            client=client,
            expected_spec=expected_spec,
        )
        return self.publish_daily.execute(result) if publish else result

    def _run(
        self,
        job_id,
        config_path,
        *,
        executable="codex",
        subscription_only_confirmed=False,
        run_experiments=False,
        client=None,
        expected_spec=None,
    ):
        store = self.store
        identifier(job_id, "job_id")
        config = self.intake.configuration(config_path)
        client = client or self.intake.connect(config.base_url)
        with self.journal.exclusive():
            journal = self.journal
            previous = journal.get(job_id)
            if previous:
                if previous["base_url"] != config.base_url:
                    raise ResearchError("保存済み接続先と設定が異なります")
                if previous["phase"] == "FINISH_PENDING":
                    return deliver(client, journal, previous)
                if previous["phase"] != "ACK":
                    self.quarantine.execute(job_id)
                    journal.save(
                        job_id,
                        "UNKNOWN",
                        detail="開始意図を再実行しません。元プロセスと両台帳の照合が必要",
                    )
                return journal.public(job_id)
            if not subscription_only_confirmed:
                raise ResearchError("--subscription-only-confirmedが必要です")
            remote = client.request(f"jobs/{job_id}").get("job", {})
            cloud_spec = remote.get("spec", {})
            if not isinstance(cloud_spec, dict):
                raise ResearchError("Taskの形式が不正です")
            if expected_spec is not None and cloud_spec != expected_spec:
                raise ResearchError("一覧取得後にTaskが変更されました。次回の取得で再確認します")
            spec = self.tasks.materialize(cloud_spec, config)
            if (
                spec["job_id"] != job_id
                or remote.get("status") != "PENDING"
                or remote.get("cancel_requested") is not False
                or not timestamp(spec["not_before"]) <= time.time() < timestamp(spec["deadline"])
            ):
                raise ResearchError("開始可能なTaskではありません")
            if any(j.job_id == job_id for j in self.jobs.find_all()):
                raise ResearchError("同名のローカルジョブがあります。自動で紐付けません")
            journal.reserve(job_id, config.base_url, spec)
            monitor = None
            try:
                path = store.root / "nightly" / job_id / "cloud-spec.json"
                self.files.write(path, canonical(spec).encode())
                self.register.execute(path)
                local_job = self.claim.execute(job_id, cloud_reserved=True).to_dict()
                if local_job["status"] != "CLAIMED":
                    raise ResearchError("ローカル取得に失敗しました")
                row = journal.get(job_id)
                if row is None:
                    raise ResearchError("接続台帳にジョブがありません")
                claimed = client.request(
                    f"jobs/{job_id}/claim",
                    {
                        "claim_id": row["claim_id"],
                        "task_revision": spec["task_revision"],
                    },
                )
                check_remote(claimed, spec, config, status="CLAIMED", token_required=True)
                token = claimed["attempt_token"]
                journal.save(job_id, "START_INTENT", token=token)
                started = client.request(
                    f"jobs/{job_id}/start",
                    {
                        "attempt_token": token,
                        "task_revision": spec["task_revision"],
                    },
                )
                check_remote(started, spec, config, status="RUNNING")
                if started.get("execution_authorized") is not True:
                    raise ResearchError("開始許可を受領できません")
                journal.save(job_id, "RUNNING")
                monitor = Monitor(client, job_id, token, spec, config)
                monitor.start()
                result = self.run_job.execute(
                    job_id,
                    executable=executable,
                    subscription_only_confirmed=True,
                    run_experiments=run_experiments,
                    claimed_token=local_job["attempt_token"],
                    cancelled=monitor.cancelled,
                    model=config.codex,
                )
                if not monitor.cancelled() and result["status"] != "UNKNOWN":
                    result = self.report.execute(job_id)
                monitor.close()
                if monitor.cancelled():
                    self.quarantine.execute(job_id)
                    outcome = "UNKNOWN"
                else:
                    outcome = result["status"]
                if outcome not in {"COMPLETED", "FAILED", "CANCELLED", "HELD", "UNKNOWN"}:
                    outcome = "UNKNOWN"
                evidence = self.jobs.find_by_id(job_id).to_dict()
                receipt = {
                    "report_id": str(uuid4()),
                    "outcome": outcome,
                    "local_attempt_id": local_job["attempt_token"],
                    "evidence_sha256": digest(canonical(evidence).encode()),
                    "note": "Local evidence recorded; no external publication",
                }
                journal.save(
                    job_id,
                    "FINISH_PENDING",
                    receipt=receipt,
                    evidence=evidence,
                    detail="保存済みの完了報告のみ再送可能",
                )
                return deliver(client, journal, journal.get(job_id))
            except BaseException as exc:
                if monitor:
                    monitor.close()
                self.quarantine.execute(job_id)
                journal.save(job_id, "UNKNOWN", detail="通信・状態不一致または中断。自動再実行なし")
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                return journal.public(job_id)


class ResolveCloudJob:
    """本人が旧プロセスを止め、両方の台帳を照合したことを記録する。再投入はしない。"""

    @inject
    def __init__(
        self,
        jobs: INightlyJobQueryRepository,
        intake: IIntakeApi,
        journal: IBridgeJournal,
    ):
        self.intake = intake
        self.journal = journal
        self.jobs = jobs

    def execute(self, job_id, config_path, note, *, client=None):
        identifier(job_id, "job_id")
        if not isinstance(note, str) or not note.strip() or len(note) > 1000:
            raise ResearchError("停止・照合結果を1〜1000文字のnoteで記録してください")
        config = self.intake.configuration(config_path)
        client = client or self.intake.connect(config.base_url)
        with self.journal.exclusive():
            journal = self.journal
            row = journal.get(job_id)
            if not row or row["base_url"] != config.base_url or row["phase"] == "ACK":
                raise ResearchError("照合対象の接続記録がありません")
            local = next((j.to_dict() for j in self.jobs.find_all() if j.job_id == job_id), None)
            if local is not None and local["status"] not in {
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                "HELD",
            }:
                raise ResearchError(
                    "先に元プロセスを停止・照合し、ローカルUNKNOWNをresolveしてください"
                )
            remote = client.request(f"jobs/{job_id}").get("job", {})
            cloud_spec = task_refs.reference(json.loads(row["spec_json"]))
            if remote.get("spec") != cloud_spec or remote.get("status") not in {
                "FAILED",
                "CANCELLED",
                "HELD",
            }:
                raise ResearchError("先に受付側の取消・UNKNOWN確定とTaskの照合が必要です")
            journal.save(job_id, "ACK", detail="手動で停止・両台帳を照合: " + note)
            return journal.public(job_id)
