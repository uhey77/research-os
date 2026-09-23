"""Explicit intake operations; only immutable Git references leave the Mac."""

import json
import os
import re
import subprocess
from datetime import datetime, time, timedelta
from pathlib import Path

from . import cloud_bridge, task_refs
from .clock import JST
from .store import atomic_write
from .validation import ResearchError, canonical, identifier, parse_json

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


def checked_job(response, config, job_id):
    job = response.get("job") if isinstance(response, dict) else None
    if not isinstance(job, dict):
        raise ResearchError("受付APIのjob応答が不正です")
    ref = task_refs.validate_reference(job.get("spec"))
    if ref["job_id"] != job_id or ref["project_id"] not in config["projects"]:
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


def manage(action, config_path, *, reference_path=None, job_id=None, client=None):
    if action not in {"register", "revise", "cancel", "show"}:
        raise ResearchError("未対応の受付操作です")
    config = cloud_bridge.configuration(config_path)
    ref = None
    if action in {"register", "revise"}:
        if reference_path is None:
            raise ResearchError("Task参照JSONが必要です")
        raw = Path(reference_path).read_bytes()
        if len(raw) > 16 * 1024:
            raise ResearchError("Task参照JSONは16KiB以内です")
        ref = task_refs.validate_reference(parse_json(raw))
        task_refs.materialize(ref, config)
        job_id = ref["job_id"]
    job_id = identifier(job_id, "job_id")
    client = client or cloud_bridge.Client(
        config["base_url"],
        os.environ.get("RESEARCH_OS_INTAKE_TOKEN", ""),
        token_name="RESEARCH_OS_INTAKE_TOKEN",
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
            elif state in {"RUNNING", "REPORT_PENDING", "UNKNOWN"} and result["cancel_requested"]:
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


def night_window(start, deadline, current=None):
    """次に来る開始時刻（JST）と、その後の最初の期限を返す。"""
    try:
        begin, end = (time.fromisoformat(v) for v in (start, deadline))
    except (TypeError, ValueError) as exc:
        raise ResearchError("開始・期限はHH:MM形式で指定してください") from exc
    current = (current or datetime.now(JST)).astimezone(JST)
    not_before = datetime.combine(current.date(), begin, JST)
    if not_before <= current:
        not_before += timedelta(days=1)
    limit = datetime.combine(not_before.date(), end, JST)
    if limit <= not_before:
        limit += timedelta(days=1)
    return not_before, limit


def resolve_commit(repository, ref, *, fetch=True):
    # 朝に本人が実行する操作なので、SSH鍵などは本人の環境をそのまま使う。
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repository)]
    if fetch:
        result = subprocess.run(
            [*command, "fetch", "--quiet", "origin"], capture_output=True, timeout=60
        )
        if result.returncode:
            raise ResearchError(
                "git fetch originに失敗しました。--no-fetchか--commitを指定できます"
            )
    result = subprocess.run(
        [*command, "rev-parse", "--verify", "--quiet", ref + "^{commit}"],
        capture_output=True,
        timeout=30,
    )
    commit = result.stdout.decode().strip()
    if result.returncode or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ResearchError(f"{ref}のcommitを解決できません")
    return commit


def enqueue(
    store,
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
    config = cloud_bridge.configuration(config_path)
    if project_id is None:
        # 研究名はコードに持たず、デプロイ済みの接続設定（受付APIの許可projectと共通）に従う。
        if len(config["projects"]) != 1:
            raise ResearchError("接続設定に複数のprojectがあります。--project-idを指定してください")
        project_id = next(iter(config["projects"]))
    identifier(project_id, "project_id")
    local = config["projects"].get(project_id)
    if not local:
        raise ResearchError("許可projectではありません")
    commit = commit or resolve_commit(local["repository"], ref, fetch=fetch)
    not_before, limit = night_window(start, deadline, current)
    job_id = f"{project_id}-{not_before:%Y%m%d}"
    trial = {
        **config,
        "projects": {**config["projects"], project_id: {**local, "code_commit": commit}},
    }
    # 設定を書き換える前に、Git内Taskと参照の妥当性を確認する。
    spec = task_refs.build(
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
    client = client or cloud_bridge.Client(
        config["base_url"],
        os.environ.get("RESEARCH_OS_INTAKE_TOKEN", ""),
        token_name="RESEARCH_OS_INTAKE_TOKEN",
    )
    try:
        existing = checked_job(client.request("jobs/" + job_id), config, job_id)
    except cloud_bridge.HTTPStatusError as exc:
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
        atomic_write(sent, json.dumps(spec, ensure_ascii=False, indent=2).encode())
    if local["code_commit"] != commit:
        atomic_write(
            config_path,
            (
                json.dumps(trial | {"base_url": config["base_url"]}, ensure_ascii=False, indent=2)
                + "\n"
            ).encode(),
        )
    result = manage(action, config_path, reference_path=sent, client=client)
    return {**result, **plan, "reference": str(sent)}
