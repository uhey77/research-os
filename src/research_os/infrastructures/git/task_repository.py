"""研究リポジトリのGitからTask本文を読み、受付用の参照を組み立てる。"""

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.spec import validate
from research_os.domain.models.settings import BridgeConfig
from research_os.domain.models.task_refs import (
    BODY_FIELDS,
    TEXT_FIELDS,
    task_path,
    validate_reference,
)
from research_os.domain.models.validation import identifier, parse_json
from research_os.domain.services.task_repository import ITaskRepository
from research_os.infrastructures.git.vcs import git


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


def read_body(repository, commit, task_id, project_id):
    if not isinstance(repository, str) or not Path(repository).is_absolute():
        raise ResearchError("研究リポジトリは絶対パスで指定してください")
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ResearchError("Taskとコードの完全なcommit SHAが必要です")
    if git(repository, "cat-file", "-t", commit).strip() != b"commit":
        raise ResearchError("Task参照にはcommitオブジェクトを指定してください")
    path = task_path(task_id)
    # ls-tree verifies the committed file itself is regular, not a symlink/submodule.
    entry = git(repository, "ls-tree", "-z", commit, "--", path)
    if not entry.startswith((b"100644 blob ", b"100755 blob ")) or entry.count(b"\0") != 1:
        raise ResearchError("指定commitに通常ファイルのTaskがありません")
    object_name = f"{commit}:{path}"
    if int(git(repository, "cat-file", "-s", object_name)) > 64 * 1024:
        raise ResearchError("Taskファイルは64KiB以内です")
    body = parse_json(git(repository, "cat-file", "blob", object_name))
    if (
        not isinstance(body, dict)
        or set(body) != BODY_FIELDS
        or type(body["schema_version"]) is not int
        or body["schema_version"] != 1
        or body["project_id"] != project_id
        or body["task_id"] != task_id
    ):
        raise ResearchError("Git内のTaskの形式・project・IDが一致しません")
    return body


def materialize(value, config: BridgeConfig):
    value = validate_reference(value)
    local = config.projects.get(value["project_id"])
    if not local or value["code_commit"] != local.code_commit:
        raise ResearchError("Taskのproject・commitがMacの許可設定と一致しません")
    body = read_body(local.repository, value["code_commit"], value["task_id"], value["project_id"])
    if type(body["task_revision"]) is not int or body["task_revision"] != value["task_revision"]:
        raise ResearchError("Git内のTask revisionが受付参照と一致しません")
    return validate(
        {
            **{k: v for k, v in value.items() if k not in {"schema_version", "task_path"}},
            "schema_version": 1,
            "repository": local.repository,
            **{k: body[k] for k in TEXT_FIELDS},
        }
    )


def build(config: BridgeConfig, project_id, task_id, job_id, not_before, deadline, *, weekly=False):
    identifier(project_id, "project_id")
    local = config.projects.get(project_id)
    if not local:
        raise ResearchError("許可projectではありません")
    body = read_body(local.repository, local.code_commit, task_id, project_id)
    try:
        start, end = (datetime.fromisoformat(v) for v in (not_before, deadline))
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ResearchError("予定・期限はタイムゾーン付きISO日時です") from exc
    spec = {
        "schema_version": 2,
        "job_id": job_id,
        "project_id": project_id,
        "scheduled_date": start.astimezone(JST).date().isoformat(),
        "kind": "nightly",
        "task_id": task_id,
        "task_revision": body["task_revision"],
        "task_path": task_path(task_id),
        "code_commit": local.code_commit,
        "not_before": start.isoformat(timespec="milliseconds"),
        "deadline": end.isoformat(timespec="milliseconds"),
        "weekly": weekly,
    }
    materialize(spec, config)
    return spec


class GitTaskRepository(ITaskRepository):
    def materialize(self, value, config):
        return materialize(value, config)

    def build(self, config, project_id, task_id, job_id, not_before, deadline, *, weekly=False):
        return build(config, project_id, task_id, job_id, not_before, deadline, weekly=weekly)

    def resolve_commit(self, repository, ref, *, fetch=True):
        return resolve_commit(repository, ref, fetch=fetch)
