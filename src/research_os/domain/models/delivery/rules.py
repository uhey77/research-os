"""配送のルールのうち、集約の外で使う検査と送信内容の組み立て。"""

import json
import re
from datetime import UTC, datetime, timedelta

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, digest


def time_after(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ResearchError("待機秒数は0以上の整数を指定してください")
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ResearchError(f"{label}が必要です")


def validate_destination(destination):
    if not re.fullmatch(r"(?:notion|slack):[A-Za-z0-9_-]{1,64}", destination):
        raise ResearchError("配送先は notion:名前 または slack:名前 を指定してください")


def build_payload(record, destination, project_id, experiment_id):
    """送信する内容の写し。手元のパスや生の証拠は含めない。(event_id, payload) を返す。"""
    revision = record["spec"]["revision"]
    summary = json.loads(canonical(record["summary"]))
    for run in summary.get("runs", []):
        run.pop("source_path", None)
    payload = {
        "format_version": 1,
        "project_id": project_id,
        "experiment_id": experiment_id,
        "revision": revision,
        "snapshot_hash": record["snapshot_hash"],
        "record_type": record["record_type"],
        "approval_reference": None,
        "question": record["spec"]["question"],
        "evaluation": record["spec"]["evaluation"],
        "summary": summary,
        "imported_at": record["imported_at"],
    }
    key = (destination, project_id, experiment_id)
    event_id = digest(canonical([*key, revision, record["snapshot_hash"]]).encode())
    payload["event_id"] = event_id
    return event_id, payload
