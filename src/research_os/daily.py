"""Daily snapshots with optional, explicitly attributed agent analysis."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .outbox import Outbox
from .runner import Coordinator
from .sync import after_import
from .validation import ResearchError, canonical, digest, parse_json


def build(store, brief=None, *, publish=False, day=None):
    day = day or datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    if datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day:
        raise ResearchError("日付はYYYY-MM-DDで指定してください")
    analysis = {
        "findings": ["AIによる考察は未実施です。"],
        "next_actions": ["研究計画と最新の実験ログを確認する。"],
        "limitations": ["ローカル台帳の確認のみ。新しい実験を実行した証拠ではありません。"],
    }
    if brief:
        analysis = parse_json(Path(brief).read_bytes())
        if set(analysis) != {"findings", "next_actions", "limitations"} or any(
            not isinstance(values, list)
            or not values
            or any(not isinstance(v, str) or not v.strip() or len(v) > 2000 for v in values)
            or len(values) > 10
            for values in analysis.values()
        ):
            raise ResearchError(
                "Daily考察はfindings/next_actions/limitationsの文字列配列が必要です（各1〜10件、2000文字以内）"
            )
    records = store.records()
    observations = []
    for record in records:
        if record.get("record_type") == "DAILY":
            continue
        store.verify(record)
        spec = record["spec"]
        observations.append(
            f"{spec['project_id']}/{spec['experiment_id']} rev {spec['revision']}: {record['summary']['validation_status']}"
        )
        if len(observations) == 20:
            break
    for attempt in Coordinator(store).list()[-10:]:
        observations.append(f"実行 {attempt['attempt_id']}: {attempt['status']}")
    for item in Outbox(store).list():
        if item["project_id"] != "research-daily" and item["status"] not in {
            "SUCCEEDED",
            "SUPERSEDED",
        }:
            observations.append(f"未完了配送 {item['event_id']}: {item['status']}")
    summary = {
        "kind": "daily",
        "analysis_performed": brief is not None,
        "validation_status": "VALID",
        "observations": observations[:40],
        **analysis,
        "planned_runs": 0,
        "valid_runs": 0,
        "value": None,
        "runs": [],
    }
    previous = [
        r
        for r in records
        if r["spec"]["project_id"] == "research-daily"
        and r["spec"]["experiment_id"] == "DAILY-" + day
    ]
    latest = max(previous, key=lambda r: r["spec"]["revision"]) if previous else None
    if latest and latest["summary"] == summary:
        store.verify(latest)
        record, created = latest, False
    else:
        spec = {
            "schema_version": 1,
            "project_id": "research-daily",
            "experiment_id": "DAILY-" + day,
            "revision": latest["spec"]["revision"] + 1 if latest else 1,
            "question": "研究の現在地・考察・次の作業",
            "runs": [],
            "evaluation": {
                "metric": "研究状況",
                "unit": "記録",
                "comparison_group": "Daily",
                "aggregation": "none",
                "evaluator_revision": "daily-v1",
            },
        }
        blobs = {"daily.json": canonical({"spec": spec, "summary": summary}).encode()}
        record, created = store._save_import(
            spec, summary, blobs, digest(blobs["daily.json"]), record_type="DAILY"
        )
    return {
        "created": created,
        "report": str(Path(record["artifact_path"]) / "report.md"),
        "sync": after_import(store, record) if publish else {"status": "LOCAL_ONLY"},
    }
