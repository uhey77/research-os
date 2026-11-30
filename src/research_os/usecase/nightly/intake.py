"""Explicit intake operations; only immutable Git references leave the Mac."""

import json
from pathlib import Path

from injector import inject

from research_os.domain.models import task_refs
from research_os.domain.models.errors import HTTPStatusError, ResearchError
from research_os.domain.models.nightly_job.spec import night_window
from research_os.domain.models.settings import BridgeConfig
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import canonical, identifier, parse_json
from research_os.domain.services.file_writer import IFileWriter
from research_os.domain.services.intake_api import IIntakeApi
from research_os.domain.services.task_repository import ITaskRepository

STATES = {
    "PENDING",
    "CLAIMED",
    "RUNNING",
    "REPORT_PENDING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "HELD",
    "UNKNOWN",
}


def checked_job(response, config: BridgeConfig, job_id):
    job = response.get("job") if isinstance(response, dict) else None
    if not isinstance(job, dict):
        raise ResearchError("受付APIのjob応答が不正です")
    ref = task_refs.validate_reference(job.get("spec"))
    if ref["job_id"] != job_id or ref["project_id"] not in config.projects:
        raise ResearchError("受付APIのjob・許可projectが一致しません")
    if (
        not isinstance(job.get("status"), str)
        or job["status"] not in STATES
        or type(job.get("cancel_requested")) is not bool
    ):
        raise ResearchError("受付APIの状態が不正です")
    # Do not echo arbitrary remote fields, notes or credentials.
    return {
        "spec": ref,
        "remote_status": job["status"],
        "cancel_requested": job["cancel_requested"],
    }


class ManageCloudJob:
    """受付APIのTaskを登録・訂正・取消・照会する。Gitの固定commitのTaskと照合してから送る。"""

    @inject
    def __init__(self, intake: IIntakeApi, tasks: ITaskRepository):
        self.intake = intake
        self.tasks = tasks

    def execute(self, action, config_path, *, reference_path=None, job_id=None, client=None):
        if action not in {"register", "revise", "cancel", "show"}:
            raise ResearchError("未対応の受付操作です")
        config = self.intake.configuration(config_path)
        ref = None
        if action in {"register", "revise"}:
            if reference_path is None:
                raise ResearchError("Task参照JSONが必要です")
            raw = Path(reference_path).read_bytes()
            if len(raw) > 16 * 1024:
                raise ResearchError("Task参照JSONは16KiB以内です")
            ref = task_refs.validate_reference(parse_json(raw))
            self.tasks.materialize(ref, config)
            job_id = ref["job_id"]
        job_id = identifier(job_id, "job_id")
        client = client or self.intake.connect(
            config.base_url, token_name="RESEARCH_OS_INTAKE_TOKEN", default=""
        )
        path = "jobs/" + job_id
        if action in {"show", "cancel"}:
            observed = checked_job(client.request(path), config, job_id)
            if action == "show":
                return {"status": "OBSERVED", **observed}
            # Old commits need not remain locally approved just to cancel a job.
            ref = observed["spec"]
        try:
            response = client.request(
                "jobs" if action == "register" else path + "/" + action,
                {} if action == "cancel" else ref,
            )
            result = checked_job(response, config, job_id)
            if action != "cancel" and canonical(result["spec"]) != canonical(ref):
                raise ResearchError("受付APIが異なるTask参照を返しました")
            if action == "cancel":
                state = result["remote_status"]
                if state == "CANCELLED":
                    effect = "CANCELLED"
                elif state in {"COMPLETED", "FAILED"}:
                    effect = "ALREADY_TERMINAL"
                elif (
                    state in {"RUNNING", "REPORT_PENDING", "UNKNOWN"} and result["cancel_requested"]
                ):
                    effect = "STOP_REQUESTED"
                else:
                    raise ResearchError("取消の反映を確認できません")
                result["cancel_effect"] = effect
            return {"status": "ACK", "action": action, **result}
        except ResearchError as exc:
            raise ResearchError(
                f"{exc}。変更は反映済みの可能性があります。cloud-showで確認し、"
                "再送する場合は同じ操作・job ID・参照JSONを使用してください"
            ) from None


class EnqueueCloudJob:
    """朝のレビュー後、その夜のTaskを受付APIへ1件登録する。同じ夜の再実行は再送・訂正として扱う。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        intake: IIntakeApi,
        tasks: ITaskRepository,
        files: IFileWriter,
        manage: ManageCloudJob,
    ):
        self.store = store
        self.intake = intake
        self.tasks = tasks
        self.files = files
        self.manage = manage

    def execute(
        self,
        config_path,
        project_id,
        task_id,
        *,
        ref="origin/main",
        commit=None,
        start="01:00",
        deadline="06:00",
        weekly=False,
        fetch=True,
        dry_run=False,
        current=None,
        client=None,
    ):
        """朝のレビュー後、その夜のTaskを1件登録する。同じ夜の再実行は再送・訂正として扱う。"""
        store = self.store
        config = self.intake.configuration(config_path)
        if project_id is None:
            # 研究名はコードに持たず、デプロイ済みの接続設定（受付APIの許可projectと共通）に従う。
            if len(config.projects) != 1:
                raise ResearchError(
                    "接続設定に複数のprojectがあります。--project-idを指定してください"
                )
            project_id = next(iter(config.projects))
        identifier(project_id, "project_id")
        local = config.projects.get(project_id)
        if not local:
            raise ResearchError("許可projectではありません")
        commit = commit or self.tasks.resolve_commit(local.repository, ref, fetch=fetch)
        not_before, limit = night_window(start, deadline, current)
        job_id = f"{project_id}-{not_before:%Y%m%d}"
        trial = config.with_commit(project_id, commit)
        # 設定を書き換える前に、Git内Taskと参照の妥当性を確認する。
        spec = self.tasks.build(
            trial,
            project_id,
            task_id,
            job_id,
            not_before.isoformat(),
            limit.isoformat(),
            weekly=weekly,
        )
        plan = {
            "job_id": job_id,
            "task_id": task_id,
            "task_revision": spec["task_revision"],
            "code_commit": commit,
            "not_before": spec["not_before"],
            "deadline": spec["deadline"],
        }
        if dry_run:
            return {"status": "DRY_RUN", **plan}
        client = client or self.intake.connect(
            config.base_url, token_name="RESEARCH_OS_INTAKE_TOKEN", default=""
        )
        try:
            existing = checked_job(client.request("jobs/" + job_id), config, job_id)
        except HTTPStatusError as exc:
            if exc.code != 404:
                raise
            existing = None
        if existing and canonical(existing["spec"]) == canonical(spec):
            action = "register"
        elif existing:
            if existing["spec"]["task_id"] != task_id:
                raise ResearchError(
                    f"{job_id}には別Task（{existing['spec']['task_id']}）が登録済みです。"
                    "同じ夜のTaskは変更できません"
                )
            if existing["remote_status"] != "PENDING":
                raise ResearchError(f"{job_id}は{existing['remote_status']}のため訂正できません")
            if spec["task_revision"] <= existing["spec"]["task_revision"]:
                raise ResearchError("訂正する場合はTaskのtask_revisionを増やしてcommitしてください")
            action = "revise"
        else:
            action = "register"
        # 送信した参照は再送・照合のため保存する（本文は含まない）。
        sent = store.root / "intake" / job_id / f"r{spec['task_revision']}-{commit[:12]}.json"
        if not sent.exists():
            self.files.write(sent, json.dumps(spec, ensure_ascii=False, indent=2).encode())
        if local.code_commit != commit:
            self.files.write(
                config_path, (trial.model_dump_json(indent=2, exclude_none=True) + "\n").encode()
            )
        result = self.manage.execute(action, config_path, reference_path=sent, client=client)
        return {**result, **plan, "reference": str(sent)}
