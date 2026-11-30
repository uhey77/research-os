"""Budgeted experiment execution, automatic collection and synchronization."""

import re
import time
from datetime import datetime
from pathlib import Path

from injector import inject

from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.repository import (
    IExecutionAttemptQueryRepository,
    IReservationQueryRepository,
)
from research_os.domain.models.experiment.spec import integer, validate
from research_os.domain.models.record_import import load_import
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.validation import (
    canonical,
    digest,
    identifier,
    parse_json,
    require_text,
)
from research_os.domain.services.container_runtime import IContainerRuntime
from research_os.domain.services.experiment_sources import IExperimentSources
from research_os.domain.services.file_writer import IFileWriter
from research_os.domain.services.reports import render_report
from research_os.usecase.daily.daily import BuildDaily
from research_os.usecase.delivery.sync import SyncAfterImport
from research_os.usecase.experiments.reserve_experiment_time import ReserveExperimentTime
from research_os.usecase.experiments.runner import Coordinator
from research_os.usecase.experiments.settle_reservation import SettleReservation


class ConfigureAutonomy:
    """自動実行を許可する研究リポジトリ・Dockerイメージ・日次の時間予算を設定する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        files: IFileWriter,
        sources: IExperimentSources,
        runtime: IContainerRuntime,
    ):
        self.runtime = runtime
        self.files = files
        self.sources = sources
        self.store = store

    def execute(self, repository, project_id, image, daily_seconds, cpus=2, memory="2g"):
        store = self.store
        repository = Path(repository).resolve(strict=True)
        identifier(project_id, "project_id")
        if self.sources.repository_root(repository) != repository:
            raise ResearchError("研究リポジトリのGitルートを指定してください")
        integer(daily_seconds, "daily_seconds", 10)
        integer(cpus, "cpus")
        if not re.fullmatch(r"[1-9][0-9]*[mg]", memory):
            raise ResearchError("memoryは512mや2gの形式で指定してください")
        policy = {
            "repository": str(repository),
            "project_id": project_id,
            "image": self.runtime.image_id(image),
            "daily_seconds": daily_seconds,
            "cpus": cpus,
            "memory": memory,
        }
        self.files.write(store.root / "autonomy.json", canonical(policy).encode())
        return policy


class AutonomyStatus:
    """自動実行の設定・時間予約・実行の試行の一覧。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        reservations: IReservationQueryRepository,
        executions: IExecutionAttemptQueryRepository,
    ):
        self.store = store
        self.reservations = reservations
        self.executions = executions

    def execute(self):
        path = self.store.root / "autonomy.json"
        return {
            "enabled": path.exists(),
            "policy": parse_json(path.read_bytes()) if path.exists() else None,
            "reservations": [r.to_dict() for r in self.reservations.find_all()],
            "executions": [e.to_dict() for e in self.executions.find_all()],
        }


class CollectExperiment:
    """正常終了した実験の出力を検査して取り込み、結果を記録して同期する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        coordinator: Coordinator,
        settle: SettleReservation,
        sync_after_import: SyncAfterImport,
        files: IFileWriter,
    ):
        self.files = files
        self.store = store
        self.coordinator = coordinator
        self.settle = settle
        self.sync_after_import = sync_after_import

    def execute(self, attempt_id):
        store = self.store
        coordinator = self.coordinator
        attempt = next((r for r in coordinator.list() if r["attempt_id"] == attempt_id), None)
        if not attempt or attempt["status"] not in {"COLLECTING", "COMPLETED"}:
            raise ResearchError("正常終了して収集待ちの実行ではありません")
        workspace = store.root / "execution" / attempt_id
        spec = validate(parse_json((workspace / "spec.json").read_bytes()))
        if digest(canonical(spec).encode()) != attempt["spec_hash"]:
            raise ResearchError("実行仕様が台帳と一致しません")
        evaluation = {**spec["evaluation"], "comparison_group": attempt["spec_hash"]}
        manifest = {
            "schema_version": 1,
            "project_id": spec["project_id"],
            "experiment_id": spec["experiment_id"],
            "revision": spec["revision"],
            "question": spec["question"],
            "evaluation": evaluation,
            "runs": [],
        }
        for run in spec["runs"]:
            source = workspace / "output" / run["key"] / "metrics.json"
            if source.is_symlink() or not source.resolve().is_relative_to(workspace / "output"):
                raise ResearchError("実験出力の参照先が範囲外です")
            metrics = parse_json(source.read_bytes())
            if set(metrics) != {"value"}:
                raise ResearchError("各runのmetrics.jsonはvalueだけを持つ数値結果にしてください")
            target = workspace / "collected" / (run["key"] + ".json")
            self.files.write(target, canonical({**evaluation, **metrics}).encode())
            manifest["runs"].append(
                {
                    "run_id": run["key"],
                    "condition": canonical(run["parameters"]),
                    "metrics_file": target.name,
                }
            )
        manifest_path = workspace / "collected" / "import.json"
        self.files.write(manifest_path, canonical(manifest).encode())
        imported_spec, summary, blobs, _ = load_import(manifest_path)
        receipt = {
            "attempt_id": attempt_id,
            "spec_hash": attempt["spec_hash"],
            "code_commit": spec["code_commit"],
            "image": parse_json((workspace / "runtime-policy.json").read_bytes())["image"],
            "started_at": attempt["started_at"],
            "exit_code": 0,
        }
        # Include fixed specification and a receipt in immutable, backed-up evidence.
        blobs["execution.json"] = canonical(receipt).encode()
        blobs["execution-spec.json"] = canonical(spec).encode()
        blobs["runtime-policy.json"] = (workspace / "runtime-policy.json").read_bytes()
        total = 0
        output_root = workspace / "output"
        for output in sorted(output_root.rglob("*")):
            if output.is_symlink() or not output.resolve().is_relative_to(output_root):
                raise ResearchError("出力に範囲外参照またはリンクがあります")
            if output.is_dir():
                continue
            if not output.is_file():
                raise ResearchError("通常ファイル以外の出力には対応しません")
            total += output.stat().st_size
            if total > 256 * 1024 * 1024 or len(blobs) >= 2000:
                raise ResearchError("自動収集の上限（256MiB・2000ファイル）を超えました")
            blobs["outputs/" + output.relative_to(output_root).as_posix()] = output.read_bytes()
        for run in spec["runs"]:
            log = workspace / (run["key"] + ".log")
            if log.exists():
                total += log.stat().st_size
                if total > 256 * 1024 * 1024 or len(blobs) >= 2000:
                    raise ResearchError("ログを含む自動収集の上限を超えました")
                blobs["logs/" + log.name] = log.read_bytes()
        snapshot = digest(canonical({k: digest(v) for k, v in blobs.items()}).encode())
        record, _ = store.save_import(imported_spec, summary, blobs, snapshot, execution=receipt)
        public_output = Path(spec["output_directory"])
        expected_output = (
            store.root
            / "results"
            / spec["project_id"]
            / spec["experiment_id"]
            / f"rev-{spec['revision']}"
        )
        if public_output.resolve() != expected_output:
            raise ResearchError("出力先が自動実験の結果領域外です")
        self.files.write(public_output / "report.md", render_report(record).encode())
        self.files.write(
            public_output / "record-location.json",
            canonical({"artifact_path": record["artifact_path"]}).encode(),
        )
        state = "COMPLETED" if summary["validation_status"] == "VALID" else "FAILED"
        coordinator.event(attempt_id, state, "成果物を自動収集・検査して保存", 0)
        self.settle.execute(attempt["spec_hash"], state)
        return {
            "attempt_id": attempt_id,
            "status": state,
            "report": str(Path(record["artifact_path"]) / "report.md"),
            "sync": self.sync_after_import.execute(record),
        }


class ExecuteExperiment:
    """固定した実験仕様を、日次の時間予算の範囲でDockerの中で1回だけ実行し、結果を収集する。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        coordinator: Coordinator,
        reserve: ReserveExperimentTime,
        settle: SettleReservation,
        collect: CollectExperiment,
        build_daily: BuildDaily,
        sources: IExperimentSources,
        runtime: IContainerRuntime,
    ):
        self.runtime = runtime
        self.sources = sources
        self.store = store
        self.coordinator = coordinator
        self.reserve = reserve
        self.settle = settle
        self.collect = collect
        self.build_daily = build_daily

    def execute(
        self, spec_path, *, workspace_origin=None, cancelled=lambda: False, job_deadline=None
    ):
        store = self.store
        path = store.root / "autonomy.json"
        if not path.exists():
            raise ResearchError("自動実行は未設定です。autonomy configureが必要です")
        policy = parse_json(path.read_bytes())
        spec = validate(parse_json(Path(spec_path).read_bytes()))
        if workspace_origin is not None:
            # 夜間ジョブは研究リポジトリそのもの（夜間用ブランチ）で作業する。設定済みのものに限る。
            repository = Path(spec["repository"]).resolve(strict=True)
            if (
                str(Path(workspace_origin).resolve()) != policy["repository"]
                or str(repository) != policy["repository"]
            ):
                raise ResearchError("夜間実験の研究リポジトリが自動実行の設定と一致しません")
        if spec["evaluation"]["aggregation"] not in {"mean", "none"}:
            raise ResearchError("自動収集はmeanまたはnone（条件別）に対応しています")
        # IDの形式はvalidateで検査済み。条件値にはプレースホルダーを残さない。
        for run in spec["runs"]:
            require_text(canonical(run["parameters"]), "run parameters")
        self.sources.verify(spec)
        expected_output = (
            store.root
            / "results"
            / spec["project_id"]
            / spec["experiment_id"]
            / f"rev-{spec['revision']}"
        )
        if Path(spec["output_directory"]).resolve() != expected_output:
            raise ResearchError(
                "output_directoryはstate-dir/results/PROJECT/EXPERIMENT/rev-Nにしてください"
            )
        inputs = parse_json(Path(spec["inputs"]["manifest"]).read_bytes())["files"]
        for item in inputs:
            if not Path(item["path"]).resolve().is_relative_to(Path(policy["repository"])):
                raise ResearchError("自動実験の入力は許可した研究リポジトリ内に限定します")
        fingerprint = digest(canonical(spec).encode())
        allowance = spec["limits"]["max_elapsed_seconds"]
        if allowance < 10:
            raise ResearchError("実行上限は停止猶予を含め10秒以上にしてください")
        day = datetime.now(JST).date().isoformat()
        deadline = time.time() + allowance
        if job_deadline is not None and deadline > job_deadline:
            raise ResearchError("実験の上限時間が夜間ジョブの残り時間を超えます")
        if cancelled():
            raise ResearchError("実験の開始前に取消または期限超過")
        adapter = self.runtime.adapter(policy, fingerprint, deadline)
        adapter.authorize(fingerprint, spec)
        self.reserve.execute(
            spec_hash=fingerprint, day=day, seconds=allowance, daily_seconds=policy["daily_seconds"]
        )
        # Reservations are charged at the full cap, even on failure; crashes never refund budget.
        try:
            result = self.coordinator.with_adapter(adapter).execute(
                spec,
                cancelled=lambda: (
                    not path.exists()
                    or parse_json(path.read_bytes()) != policy
                    or cancelled()
                    or (job_deadline is not None and time.time() >= job_deadline)
                ),
            )
            if result["status"] == "COLLECTING":
                result = self.collect.execute(result["attempt_id"])
        except BaseException:
            # Surface failures through the same durable Daily/outbox path; never retry execution.
            try:
                attempts = [r for r in self.coordinator.list() if r["spec_hash"] == fingerprint]
                if not attempts or all(r["status"] == "FAILED" for r in attempts):
                    self.settle.execute(fingerprint, "FAILED")
                self.build_daily.execute(publish=True)
            except Exception:
                pass  # Preserve the original execution error and durable UNKNOWN state.
            raise
        if result["status"] not in {"UNKNOWN", "COLLECTING", "RUNNING", "STARTING"}:
            self.settle.execute(fingerprint, result["status"])
        if result["status"] in {"FAILED", "CANCELLED", "UNKNOWN"} and "sync" not in result:
            result["notification"] = self.build_daily.execute(publish=True)
        return result


class ReconcileExperiment:
    """記録したコンテナの停止状態を照合する。実験を始めたり繰り返したりはしない。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        coordinator: Coordinator,
        settle: SettleReservation,
        collect: CollectExperiment,
        files: IFileWriter,
        runtime: IContainerRuntime,
    ):
        self.runtime = runtime
        self.files = files
        self.store = store
        self.coordinator = coordinator
        self.settle = settle
        self.collect = collect

    def execute(self, attempt_id):
        store = self.store
        coordinator = self.coordinator
        attempt = next((r for r in coordinator.list() if r["attempt_id"] == attempt_id), None)
        if not attempt or attempt["status"] != "UNKNOWN":
            raise ResearchError(
                "UNKNOWNの実行だけを照合できます。稼働中のControllerは先に停止してください"
            )
        workspace = store.root / "execution" / attempt_id
        spec = validate(parse_json((workspace / "spec.json").read_bytes()))
        if digest(canonical(spec).encode()) != attempt["spec_hash"]:
            raise ResearchError("保存仕様と台帳が一致しません")
        states = []
        for run in spec["runs"]:
            identity = workspace / (run["key"] + ".container.json")
            if not identity.exists():
                continue
            name = parse_json(identity.read_bytes())["name"]
            if not re.fullmatch(r"research-os-[a-f0-9]{32}", name):
                raise ResearchError("コンテナ識別子が不正です")
            state = self.runtime.inspect(name)
            if state["Running"] or state["Status"] not in {"created", "exited", "dead"}:
                raise ResearchError("まだ稼働中または状態不明です。再投入しません")
            if state["Status"] == "exited":
                self.files.write(
                    workspace / (run["key"] + ".log"), self.runtime.logs(name).encode()
                )
            states.append(state)
        completed = len(states) == len(spec["runs"]) and all(
            s["Status"] == "exited" and s["ExitCode"] == 0 for s in states
        )
        state = "COLLECTING" if completed else "FAILED"
        coordinator.event(attempt_id, state, "記録されたコンテナの停止状態を照合。自動再実行なし")
        if completed:
            return self.collect.execute(attempt_id)
        self.settle.execute(attempt["spec_hash"], "FAILED")
        return {"attempt_id": attempt_id, "status": state}
