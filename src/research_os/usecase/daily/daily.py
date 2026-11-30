"""Daily snapshots with optional, explicitly attributed agent analysis."""

from datetime import datetime
from pathlib import Path

from injector import inject

from research_os.domain.models.clock import JST
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.kinds import JOB_STATUS
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import canonical, digest, parse_json
from research_os.usecase.delivery.sync import SyncAfterImport
from research_os.usecase.experiments.runner import Coordinator

# Dailyは研究横断の記録として、この固定のproject_idに保存する。
DAILY_PROJECT = "research-daily"
# 数値検査の状態の表示名。
VALIDATION = {"VALID": "適合", "INVALID": "不適合"}


class BuildDaily:
    """その日のDailyを作る。台帳から観測した事実と、AIの考察を分けて記録する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        jobs: INightlyJobQueryRepository,
        deliveries: IDeliveryQueryService,
        coordinator: Coordinator,
        sync_after_import: SyncAfterImport,
    ):
        self.store = store
        self.jobs = jobs
        self.deliveries = deliveries
        self.coordinator = coordinator
        self.sync_after_import = sync_after_import

    def execute(self, brief=None, *, publish=False, day=None, nightly_job_id=None):
        store = self.store
        day = day or datetime.now(JST).date().isoformat()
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
                f"{spec['experiment_id']}（第{spec['revision']}版）：数値検査 "
                + VALIDATION.get(
                    record["summary"]["validation_status"], record["summary"]["validation_status"]
                )
            )
            if len(observations) == 20:
                break
        for attempt in self.coordinator.list()[-10:]:
            observations.append(f"実験の実行 {attempt['attempt_id']}：{attempt['status']}")
        for item in self.deliveries.find_all():
            if item["project_id"] != DAILY_PROJECT and item["status"] not in {
                "SUCCEEDED",
                "SUPERSEDED",
            }:
                observations.append(
                    f"未完了の配送：{item['experiment_id']} → {item['destination']}（{item['status']}）"
                )
        night_jobs = [j.to_dict() for j in self.jobs.find_all()]
        night_observations = [
            f"夜間ジョブ {job['job_id']}（Task {job['spec']['task_id']}）："
            + JOB_STATUS.get(job["status"], job["status"])
            + ("" if job["status"] == "COMPLETED" else f"。{job['detail']}")
            for job in night_jobs[-10:]
        ]
        observations = night_observations + observations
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
        if nightly_job_id is not None:
            job = self.jobs.find_by_id(nightly_job_id).to_dict()
            summary.update(nightly_sections(store, job, records, self.coordinator.list()))
        latest = store.latest(DAILY_PROJECT, "DAILY-" + day)
        if latest and latest["summary"] == summary:
            store.verify(latest)
            record, created = latest, False
        else:
            spec = {
                "schema_version": 1,
                "project_id": DAILY_PROJECT,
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
            record, created = store.save_import(
                spec, summary, blobs, digest(blobs["daily.json"]), record_type="DAILY"
            )
        return {
            "created": created,
            "project_id": record["spec"]["project_id"],
            "experiment_id": record["spec"]["experiment_id"],
            "revision": record["spec"]["revision"],
            "snapshot_hash": record["snapshot_hash"],
            "report": str(Path(record["artifact_path"]) / "report.md"),
            "sync": self.sync_after_import.execute(record) if publish else {"status": "LOCAL_ONLY"},
        }


def nightly_sections(store, job, records, attempts):
    """Keep pre-execution model text separate from verified, post-execution facts."""
    planning = job["result"].get("brief")
    facts = []
    for link in job["result"].get("experiments", []):
        matching = [a for a in attempts if a["spec_hash"] == link["spec_hash"]]
        if len(matching) > 1:
            raise ResearchError("夜間ジョブに対応する実験台帳が複数あります")
        if not matching:
            facts.append(
                f"実験（仕様 {link['spec_hash'][:7]}）の実行記録が見つかりません。完了とは扱いません。"
            )
            continue
        attempt = matching[0]
        if link.get("attempt_id") and link["attempt_id"] != attempt["attempt_id"]:
            raise ResearchError("夜間ジョブと実験のattempt IDが一致しません")
        facts.append(f"実験の実行 {attempt['attempt_id']}：{attempt['status']}")
        results = [
            r for r in records if r.get("execution", {}).get("attempt_id") == attempt["attempt_id"]
        ]
        if not results:
            facts.append("検証済みの結果はまだ登録されていません。数値は確定していません。")
        for record in results:
            store.verify(record)
            if record["execution"]["spec_hash"] != link["spec_hash"]:
                raise ResearchError("実験結果の仕様ハッシュが夜間ジョブと一致しません")
            spec, result = record["spec"], record["summary"]
            facts.append(
                f"{spec['experiment_id']}（第{spec['revision']}版）：数値検査 "
                + VALIDATION.get(result["validation_status"], result["validation_status"])
            )
            for run in result["runs"][:20]:
                value = str(run["value"]) if run["valid"] else "未確定"
                facts.append(
                    f"条件 {run['run_id']}: {spec['evaluation']['metric']} = {value} {spec['evaluation']['unit']}"
                )
            if len(result["runs"]) > 20:
                facts.append("21件目以降の条件は実験レポートを参照してください。")
    if not job["result"].get("experiments"):
        facts.append("今回は実験を実行していません。")
    analysis = job["result"].get("analysis")
    if analysis:
        # 実験後にCodexが出力を読んでまとめた考察。数値は上の検証済み結果を正とする。
        written = {
            "analysis_performed": True,
            "findings": analysis["findings"],
            "next_actions": analysis["next_actions"],
            "limitations": [
                "実験後の考察は、実験の出力を読んだCodexがまとめたものです。"
                "数値は上の検証済み結果を正としてください。",
                *analysis["limitations"][:9],
            ],
        }
    elif job["result"].get("analysis_error"):
        written = {
            "analysis_performed": False,
            "findings": [
                "実験後の結果のまとめに失敗しました（"
                + job["result"]["analysis_error"][:200]
                + "）。実験の結果は上の実行状態を確認してください。"
            ],
            "next_actions": ["上記の実行状態・検証済み結果を確認し、実験メモを作成してください。"],
            "limitations": [
                "以下の実験前メモは過去の判断です。実験後の考察や現在の実行指示ではありません。"
            ],
        }
    else:
        written = {
            "analysis_performed": False,
            "findings": ["実験後の結果に基づくAI考察は未実施です。"],
            "next_actions": ["上記の実行状態・検証済み結果を確認し、次のTaskを判断してください。"],
            "limitations": [
                "以下の実験前メモは過去の判断です。実験後の考察や現在の実行指示ではありません。"
            ],
        }
    return {
        "planning": {
            "job_id": job["job_id"],
            "task_id": job["spec"]["task_id"],
            "task_revision": job["spec"]["task_revision"],
            "objective": job["spec"]["objective"],
            "status": job["status"],
            "detail": job["detail"],
            "brief": planning,
            "tests": job["result"].get("tests", []),
        },
        "execution_observations": facts,
        **written,
    }
