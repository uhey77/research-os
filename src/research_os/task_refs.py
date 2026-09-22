"""Task bodies live in research repositories; the queue receives references only."""

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .nightly_jobs import validate
from .validation import ResearchError, identifier, parse_json

BODY_FIELDS = {
    "schema_version",
    "project_id",
    "task_id",
    "task_revision",
    "objective",
    "rationale",
    "acceptance_criteria",
}
TEXT_FIELDS = {"objective", "rationale", "acceptance_criteria"}
REF_FIELDS = {
    "schema_version",
    "job_id",
    "project_id",
    "scheduled_date",
    "kind",
    "task_id",
    "task_revision",
    "task_path",
    "code_commit",
    "not_before",
    "deadline",
    "weekly",
}


def task_path(task_id):
    return f"research/tasks/{identifier(task_id, 'task_id')}.json"


def reference(local_spec):
    """Explicit allowlist prevents local text, paths, and evidence leaking to the API."""
    validate(local_spec)
    return {
        **{key: local_spec[key] for key in REF_FIELDS - {"schema_version", "task_path"}},
        "schema_version": 2,
        "task_path": task_path(local_spec["task_id"]),
    }


def validate_reference(value):
    if (
        not isinstance(value, dict)
        or set(value) != REF_FIELDS
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 2
    ):
        raise ResearchError("クラウド依頼は本文を含まないschema_version 2のTask参照が必要です")
    if value["task_path"] != task_path(value["task_id"]):
        raise ResearchError("Taskはresearch/tasks/Task-ID.jsonに置いてください")
    # Reuse the local contract's identity, revision, date, deadline and SHA validation.
    validate(
        {
            **{k: v for k, v in value.items() if k not in {"schema_version", "task_path"}},
            "schema_version": 1,
            "repository": "/validation-only",
            **{k: "validation-only" for k in TEXT_FIELDS},
        }
    )
    return dict(value)


def read_body(repository, commit, task_id, project_id):
    from .codex_runner import git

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


def materialize(value, config):
    value = validate_reference(value)
    local = config["projects"].get(value["project_id"])
    if not local or value["code_commit"] != local["code_commit"]:
        raise ResearchError("Taskのproject・commitがMacの許可設定と一致しません")
    body = read_body(
        local["repository"], value["code_commit"], value["task_id"], value["project_id"]
    )
    if type(body["task_revision"]) is not int or body["task_revision"] != value["task_revision"]:
        raise ResearchError("Git内のTask revisionが受付参照と一致しません")
    return validate(
        {
            **{k: v for k, v in value.items() if k not in {"schema_version", "task_path"}},
            "schema_version": 1,
            "repository": local["repository"],
            **{k: body[k] for k in TEXT_FIELDS},
        }
    )


def build(config, project_id, task_id, job_id, not_before, deadline, *, weekly=False):
    identifier(project_id, "project_id")
    local = config["projects"].get(project_id)
    if not local:
        raise ResearchError("許可projectではありません")
    body = read_body(local["repository"], local["code_commit"], task_id, project_id)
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
        "scheduled_date": start.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat(),
        "kind": "nightly",
        "task_id": task_id,
        "task_revision": body["task_revision"],
        "task_path": task_path(task_id),
        "code_commit": local["code_commit"],
        "not_before": start.isoformat(timespec="milliseconds"),
        "deadline": end.isoformat(timespec="milliseconds"),
        "weekly": weekly,
    }
    materialize(spec, config)
    return spec
