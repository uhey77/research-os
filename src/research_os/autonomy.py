"""Budgeted experiment execution, automatic collection and synchronization."""

import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .docker_runner import DockerAdapter, image_id
from .experiments import git, integer, validate, verify_sources
from .runner import Coordinator
from .store import atomic_write, now
from .sync import after_import
from .validation import ResearchError, canonical, digest, load_import, parse_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS autonomy_reservations (
 spec_hash TEXT PRIMARY KEY, day TEXT NOT NULL, seconds INTEGER NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


def configure(store, repository, project_id, image, daily_seconds, cpus=2, memory="2g"):
    from .validation import identifier

    repository = Path(repository).resolve(strict=True)
    identifier(project_id, "project_id")
    if (
        Path(git(repository, "rev-parse", "--show-toplevel").decode().strip()).resolve()
        != repository
    ):
        raise ResearchError("研究リポジトリのGitルートを指定してください")
    integer(daily_seconds, "daily_seconds", 10)
    integer(cpus, "cpus")
    if not re.fullmatch(r"[1-9][0-9]*[mg]", memory):
        raise ResearchError("memoryは512mや2gの形式で指定してください")
    policy = {
        "repository": str(repository),
        "project_id": project_id,
        "image": image_id(image),
        "daily_seconds": daily_seconds,
        "cpus": cpus,
        "memory": memory,
    }
    atomic_write(store.root / "autonomy.json", canonical(policy).encode())
    return policy


def status(store):
    path = store.root / "autonomy.json"
    with store.connection() as db:
        db.executescript(SCHEMA)
        reservations = [
            dict(row)
            for row in db.execute("SELECT * FROM autonomy_reservations ORDER BY created_at")
        ]
    return {
        "enabled": path.exists(),
        "policy": parse_json(path.read_bytes()) if path.exists() else None,
        "reservations": reservations,
        "executions": Coordinator(store).list(),
    }


def execute(store, spec_path, *, workspace_origin=None, cancelled=lambda: False, job_deadline=None):
    path = store.root / "autonomy.json"
    if not path.exists():
        raise ResearchError("自動実行は未設定です。autonomy configureが必要です")
    policy = parse_json(path.read_bytes())
    source_policy = dict(policy)
    spec = validate(parse_json(Path(spec_path).read_bytes()))
    if workspace_origin is not None:
        # A nightly runner passes its private clone while preserving the configured origin.
        repository = Path(spec["repository"]).resolve(strict=True)
        if (
            str(Path(workspace_origin).resolve()) != policy["repository"]
            or not repository.is_relative_to(store.root / "nightly")
            or repository.name != "workspace"
        ):
            raise ResearchError("夜間実験の元リポジトリまたは専用作業領域が未許可です")
        policy["repository"] = str(repository)
    if spec["evaluation"]["aggregation"] not in {"mean", "none"}:
        raise ResearchError("自動収集はmeanまたはnone（条件別）に対応しています")
    from .validation import identifier, require_text

    for field in ("project_id", "experiment_id"):
        identifier(spec[field], field)
    for run in spec["runs"]:
        identifier(run["key"], "run key")
        require_text(canonical(run["parameters"]), "run parameters")
    verify_sources(spec)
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
    day = datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    deadline = time.time() + allowance
    if job_deadline is not None and deadline > job_deadline:
        raise ResearchError("実験の上限時間が夜間ジョブの残り時間を超えます")
    if cancelled():
        raise ResearchError("実験の開始前に取消または期限超過")
    adapter = DockerAdapter(policy, fingerprint, deadline)
    adapter.authorize(fingerprint, spec)
    with store.connection() as db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM autonomy_reservations WHERE status='RESERVED'").fetchone():
            raise ResearchError("未完了の予約があります。実プロセスを照合してください")
        used = db.execute(
            "SELECT COALESCE(SUM(seconds),0) FROM autonomy_reservations WHERE day=?", (day,)
        ).fetchone()[0]
        if used + allowance > policy["daily_seconds"]:
            raise ResearchError("本日の実験時間上限を超えます")
        if db.execute(
            "SELECT 1 FROM autonomy_reservations WHERE spec_hash=?", (fingerprint,)
        ).fetchone():
            raise ResearchError("同じ実行仕様は予約済みです。自動再試行しません")
        db.execute(
            "INSERT INTO autonomy_reservations VALUES (?,?,?,?,?)",
            (fingerprint, day, allowance, "RESERVED", now()),
        )
        db.commit()
    # Reservations are charged at the full cap, even on failure; crashes never refund budget.
    try:
        result = Coordinator(store, adapter).execute(
            spec,
            cancelled=lambda: (
                not path.exists()
                or parse_json(path.read_bytes()) != source_policy
                or cancelled()
                or (job_deadline is not None and time.time() >= job_deadline)
            ),
        )
        if result["status"] == "COLLECTING":
            result = collect(store, result["attempt_id"])
    except BaseException:
        # Surface failures through the same durable Daily/outbox path; never retry execution.
        try:
            attempts = [r for r in Coordinator(store).list() if r["spec_hash"] == fingerprint]
            if not attempts or all(r["status"] == "FAILED" for r in attempts):
                with store.connection() as db:
                    db.execute(
                        "UPDATE autonomy_reservations SET status='FAILED' WHERE spec_hash=?",
                        (fingerprint,),
                    )
                    db.commit()
            from .daily import build

            build(store, publish=True)
        except Exception:
            pass  # Preserve the original execution error and durable UNKNOWN state.
        raise
    if result["status"] not in {"UNKNOWN", "COLLECTING", "RUNNING", "STARTING"}:
        with store.connection() as db:
            db.execute(
                "UPDATE autonomy_reservations SET status=? WHERE spec_hash=?",
                (result["status"], fingerprint),
            )
            db.commit()
    if result["status"] in {"FAILED", "CANCELLED", "UNKNOWN"} and "sync" not in result:
        from .daily import build

        result["notification"] = build(store, publish=True)
    return result


def collect(store, attempt_id):
    coordinator = Coordinator(store)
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
        atomic_write(target, canonical({**evaluation, **metrics}).encode())
        manifest["runs"].append(
            {
                "run_id": run["key"],
                "condition": canonical(run["parameters"]),
                "metrics_file": target.name,
            }
        )
    manifest_path = workspace / "collected" / "import.json"
    atomic_write(manifest_path, canonical(manifest).encode())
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
    from .reports import render_report

    record, _ = store._save_import(imported_spec, summary, blobs, snapshot, execution=receipt)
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
    atomic_write(public_output / "report.md", render_report(record).encode())
    atomic_write(
        public_output / "record-location.json",
        canonical({"artifact_path": record["artifact_path"]}).encode(),
    )
    state = "COMPLETED" if summary["validation_status"] == "VALID" else "FAILED"
    coordinator.event(attempt_id, state, "成果物を自動収集・検査して保存", 0)
    with store.connection() as db:
        db.executescript(SCHEMA)
        db.execute(
            "UPDATE autonomy_reservations SET status=? WHERE spec_hash=?",
            (state, attempt["spec_hash"]),
        )
        db.commit()
    return {
        "attempt_id": attempt_id,
        "status": state,
        "report": str(Path(record["artifact_path"]) / "report.md"),
        "sync": after_import(store, record),
    }


def reconcile(store, attempt_id):
    """Inspect recorded container identities; never start or repeat an experiment."""
    from .docker_runner import docker

    coordinator = Coordinator(store)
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
        state = parse_json(docker("inspect", "--format", "{{json .State}}", name))
        if state["Running"] or state["Status"] not in {"created", "exited", "dead"}:
            raise ResearchError("まだ稼働中または状態不明です。再投入しません")
        if state["Status"] == "exited":
            atomic_write(workspace / (run["key"] + ".log"), docker("logs", name).encode())
        states.append(state)
    completed = len(states) == len(spec["runs"]) and all(
        s["Status"] == "exited" and s["ExitCode"] == 0 for s in states
    )
    state = "COLLECTING" if completed else "FAILED"
    coordinator.event(attempt_id, state, "記録されたコンテナの停止状態を照合。自動再実行なし")
    if completed:
        return collect(store, attempt_id)
    with store.connection() as db:
        db.executescript(SCHEMA)
        db.execute(
            "UPDATE autonomy_reservations SET status='FAILED' WHERE spec_hash=?",
            (attempt["spec_hash"],),
        )
        db.commit()
    return {"attempt_id": attempt_id, "status": state}
