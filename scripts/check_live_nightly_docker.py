"""Opt-in real Codex -> Docker -> collection -> local Daily, using synthetic data."""

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from check_autonomy import PROGRAM
from check_live_nightly import check

from research_os.controllers.container import build_container
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.validation import canonical, digest
from research_os.infrastructures.docker.docker_runner import docker
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.git import nightly_branch
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.experiments import autonomy
from research_os.usecase.experiments.runner import Coordinator
from research_os.usecase.nightly import codex_runner
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob

PREPARE = """import hashlib, json, subprocess
from pathlib import Path
workspace = Path.cwd().resolve()
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
spec = json.loads(Path("experiment-template.json").read_text())
spec["repository"] = str(workspace)
spec["code_commit"] = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip()
spec["environment_lock_sha256"] = sha(Path("uv.lock"))
manifest = workspace / "inputs.json"
manifest.write_text(json.dumps({"files": [{"path": str(workspace / "input.txt"), "sha256": sha(Path("input.txt"))}]}))
spec["inputs"] = {"manifest": str(manifest), "manifest_sha256": sha(manifest)}
Path("experiment.json").write_text(json.dumps(spec, ensure_ascii=False))
assert spec["limits"]["paid_api_budget_jpy"] == 0
assert spec["network"]["experiment_access"] is False
print("SYNTHETIC_SPEC_PREPARED")
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--subscription-only-confirmed", action="store_true", required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    source = root / "source"
    source.mkdir()
    store = Store(root / "state")
    project, experiment = "synthetic-nightly-docker", "SYNTHETIC-DOCKER-001"
    image = json.loads(docker("image", "inspect", "python:3.13-slim"))[0]["Id"]
    template = {
        "schema_version": 2,
        "project_id": project,
        "experiment_id": experiment,
        "revision": 1,
        "question": "【合成データ】2と4の平均とDocker隔離の接続確認。研究結果ではない。",
        "repository": "",
        "code_commit": "",
        "environment_lock_path": "uv.lock",
        "environment_lock_sha256": "",
        "entrypoint": {"argv": ["python", "/code/main.py"]},
        "inputs": {},
        "evaluation": {
            "metric": "synthetic_value",
            "unit": "test-only",
            "evaluator_revision": "synthetic-v1",
            "aggregation": "none",
        },
        "runs": [{"key": "synthetic", "parameters": {"synthetic": True}, "seed": 0}],
        "runner_profile": "local-cpu",
        "limits": {
            "max_parallel_runs": 1,
            "max_runs": 1,
            "max_elapsed_seconds": 60,
            "paid_api_budget_jpy": 0,
        },
        "network": {"experiment_access": False, "allowed_destinations": []},
        "analysis": {"enabled": False, "max_calls": 0},
        "experiment_retries": 0,
        "output_directory": str(store.root / "results" / project / experiment / "rev-1"),
    }
    for name, data in {
        "main.py": PROGRAM,
        "prepare_spec.py": PREPARE,
        "input.txt": "synthetic input",
        "uv.lock": "# synthetic stdlib only\n",
        "experiment-template.json": canonical(template),
        "README.md": "# Synthetic Docker handoff\n合成検証専用。main.pyはDockerランナーだけが実行する。\n",
    }.items():
        atomic_write(source / name, data.encode())
    git = nightly_branch.git
    git(source, "init", "-q")
    git(source, "add", ".")
    git(
        source,
        "-c",
        "user.name=Research OS synthetic check",
        "-c",
        "user.email=synthetic@example.invalid",
        "commit",
        "-qm",
        "Synthetic Docker handoff fixture",
    )
    commit = git(source, "rev-parse", "HEAD").decode().strip()
    (source / "README.md").write_text("Uncommitted synthetic user work; preserve this.\n")
    (source / "user-notes.txt").write_text("Untracked synthetic notes; preserve this.\n")
    before = {p.name: digest(p.read_bytes()) for p in source.iterdir() if p.is_file()}
    original_status = git(source, "status", "--porcelain")
    build_container(store).get(autonomy.ConfigureAutonomy).execute(
        source, project, image, daily_seconds=60, cpus=1, memory="512m"
    )
    start = datetime.now(ZoneInfo("Asia/Tokyo"))
    job_spec = {
        "schema_version": 1,
        "job_id": "live-codex-docker",
        "project_id": project,
        "scheduled_date": start.date().isoformat(),
        "kind": "nightly",
        "task_id": "synthetic-docker-handoff",
        "task_revision": 1,
        "objective": "この専用cloneでpython3 prepare_spec.pyを1回実行し、SYNTHETIC_SPEC_PREPAREDを確認してください。生成したexperiment.json・inputs.jsonの固定commit・ハッシュ・入力パスを確認し、最終JSONのexperiment_specsには必ずexperiment.jsonの1件を指定してください。",
        "rationale": "本人が許可した合成実験の接続確認。Codexが仕様を準備し、終了後にランナーが実Dockerで実行する。",
        "acceptance_criteria": "既存ファイルは編集しない。main.py・Dockerコマンド・実験は自分で実行しない。commit・外部投稿・サブエージェントなし。現時点では実験未実行であることを最終JSONに明記し、結果の数値を推測しない。next_actions・limitationsも空配列にしない。",
        "not_before": (start - timedelta(seconds=1)).isoformat(),
        "deadline": (start + timedelta(minutes=6)).isoformat(),
        "weekly": False,
        "repository": str(source),
        "code_commit": commit,
    }
    path = root / "job.json"
    atomic_write(path, canonical(job_spec).encode())
    atomic_write(
        root / "source-before.json", canonical({"files": before, "commit": commit}).encode()
    )
    build_container(store).get(RegisterNightlyJob).execute(path)
    os.environ["HARNESS_SECRET_SENTINEL"] = "synthetic-not-a-secret"
    print(
        canonical(
            {
                "root": str(root),
                "status": "STARTING",
                "image": image,
                "deadline": job_spec["deadline"],
            }
        ),
        flush=True,
    )
    job = (
        build_container(store)
        .get(codex_runner.RunNightlyJob)
        .execute(job_spec["job_id"], subscription_only_confirmed=True, run_experiments=True)
    )
    atomic_write(root / "run-result.json", canonical(job).encode())
    print(
        canonical(
            {
                "status": job["status"],
                "detail": job["detail"],
                "directory": job["result"].get("directory"),
            }
        ),
        flush=True,
    )
    check(job["status"] == "REPORT_PENDING", "実験接続が完了していません。記録を照合してください")
    check(
        before == {p.name: digest(p.read_bytes()) for p in source.iterdir() if p.is_file()},
        "元ファイルが変わりました",
    )
    check(git(source, "rev-parse", "HEAD").decode().strip() == commit, "元のHEADが変わりました")
    check(git(source, "status", "--porcelain") == original_status, "元のGit状態が変わりました")
    attempts = build_container(store).get(Coordinator).list()
    check(
        len(attempts) == 1 and attempts[0]["status"] == "COMPLETED",
        "実験が1件だけ完了した状態ではありません",
    )
    attempt = attempts[0]
    check(
        job["result"]["experiments"]
        == [
            {
                "spec_hash": attempt["spec_hash"],
                "status": "COMPLETED",
                "attempt_id": attempt["attempt_id"],
            }
        ],
        "夜間ジョブと実験の紐付けが不一致です",
    )
    execution_dir = store.root / "execution" / attempt["attempt_id"]
    metrics = json.loads((execution_dir / "output/synthetic/metrics.json").read_text())
    check(metrics == {"value": 3.0}, "合成計算の結果が不一致です")
    check(
        "synthetic isolation checks passed" in (execution_dir / "synthetic.log").read_text(),
        "隔離検査が成功していません",
    )
    records = store.records()
    check(
        len(records) == 1 and records[0]["record_type"] == "AUTOMATED_EXECUTION",
        "実験記録が不正です",
    )
    check(records[0]["summary"]["validation_status"] == "VALID", "数値検査が不適合です")
    check(records[0]["execution"]["image"] == image, "実行イメージが一致しません")
    runtime = json.loads((execution_dir / "synthetic.container.json").read_text())
    container = json.loads(docker("inspect", runtime["name"]))[0]
    check(
        not container["State"]["Running"] and container["State"]["ExitCode"] == 0,
        "コンテナ終了を確認できません",
    )
    check(container["HostConfig"]["NetworkMode"] == "none", "ネットワーク設定が不一致です")
    check(container["HostConfig"]["ReadonlyRootfs"], "root filesystemが読取専用ではありません")
    report = build_container(store).get(codex_runner.ReportNightlyJob).execute(job_spec["job_id"])
    check(report["status"] == "COMPLETED", "Daily作成が完了していません")
    check(
        build_container(store).get(codex_runner.ReportNightlyJob).execute(job_spec["job_id"])
        == report,
        "Dailyが冪等ではありません",
    )
    records = store.records()
    check(len(records) == 2, "実験1件・Daily1件以外の記録があります")
    for record in records:
        store.verify(record)
    check(
        not build_container(store).get(IDeliveryQueryService).find_all(),
        "外部配送が登録されています",
    )
    check(
        report["result"]["daily"]["sync"] == {"status": "LOCAL_ONLY"}, "Dailyが外部同期されました"
    )
    check(
        build_container(store).get(autonomy.AutonomyStatus).execute()["reservations"][0]["seconds"]
        == 60,
        "時間予約が不一致です",
    )
    receipt = {
        "status": "PASSED",
        "synthetic": True,
        "job_status": report["status"],
        "codex_exit_code": job["result"]["exit_code"],
        "experiment_status": attempt["status"],
        "attempt_id": attempt["attempt_id"],
        "value": metrics["value"],
        "source_unchanged": True,
        "container": runtime["name"],
        "container_exit_code": 0,
        "image": image,
        "isolation_checks_passed": True,
        "daily_idempotent": True,
        "external_deliveries": 0,
        "daily_report": report["result"]["daily"]["report"],
        "experiment_report": str(Path(records[1]["artifact_path"]) / "report.md"),
    }
    atomic_write(root / "receipt.json", canonical(receipt).encode())
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
