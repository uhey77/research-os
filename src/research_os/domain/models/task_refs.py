"""Task bodies live in research repositories; the queue receives references only."""

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.spec import validate
from research_os.domain.models.validation import identifier

# Task本文のうち、Slack Dailyで本人と決める項目。
TASK_FIELDS = ("objective", "rationale", "acceptance_criteria")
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
