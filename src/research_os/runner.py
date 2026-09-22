"""Run lifecycle for an isolated execution adapter; no production adapter enabled."""

import shutil
import time
from pathlib import Path
from uuid import uuid4

from .experiments import git, validate, verify_sources
from .store import atomic_write, now
from .validation import ResearchError, canonical, digest, parse_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_attempts (
 attempt_id TEXT PRIMARY KEY, spec_hash TEXT NOT NULL, run_key TEXT NOT NULL,
 status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
 exit_code INTEGER, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL,
 observed_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
);
"""


class UnconfiguredAdapter:
    def spawn(self, spec, run, workspace):
        raise ResearchError("OS隔離済みの実行アダプターが未設定です")

    def authorize(self, spec_hash, spec):
        raise ResearchError("本人承認とOS隔離を検証する実行アダプターが未設定です")


def stage(spec, destination):
    """Copy fixed Git files and verified inputs without following archive links."""
    validate(spec)
    verify_sources(spec)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    try:
        code = destination / "code"
        code.mkdir()
        tree = git(spec["repository"], "ls-tree", "-rz", "--full-tree", spec["code_commit"])
        links = []
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            path = Path(raw_path.decode("utf-8"))
            if (
                path.is_absolute()
                or ".." in path.parts
                or kind != b"blob"
                or mode not in {b"100644", b"100755", b"120000"}
            ):
                raise ResearchError("固定コードに未対応のリンク・サブモジュールがあります")
            target = code / path
            content = git(spec["repository"], "cat-file", "blob", oid.decode())
            if mode == b"120000":
                links.append((target, content.decode()))
                continue
            atomic_write(target, content)
            target.chmod(0o500 if mode == b"100755" else 0o400)
        for target, link in links:
            if Path(link).is_absolute():
                raise ResearchError("固定コードに絶対パスのリンクがあります")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(link)
        for target, _ in links:
            if not target.resolve().is_relative_to(code):
                raise ResearchError("固定コードに範囲外のリンクがあります")
        if (
            digest((code / spec["environment_lock_path"]).read_bytes())
            != spec["environment_lock_sha256"]
        ):
            raise ResearchError("展開した依存ロックが固定仕様と一致しません")
        raw = Path(spec["inputs"]["manifest"]).read_bytes()
        if digest(raw) != spec["inputs"]["manifest_sha256"]:
            raise ResearchError("準備中に入力manifestが変わりました")
        manifest = parse_json(raw)
        copied = []
        for index, item in enumerate(manifest["files"]):
            data = Path(item["path"]).read_bytes()
            if digest(data) != item["sha256"]:
                raise ResearchError("準備中に入力ファイルが変わりました")
            relative = f"inputs/{index:06d}"
            atomic_write(destination / relative, data)
            (destination / relative).chmod(0o400)
            copied.append(
                {"original_path": item["path"], "staged_path": relative, "sha256": item["sha256"]}
            )
        atomic_write(destination / "inputs.json", canonical({"files": copied}).encode())
        atomic_write(destination / "spec.json", canonical(spec).encode())
        (destination / "output").mkdir()
        return {
            "directory": str(destination),
            "input_files": len(copied),
            "spec_hash": digest(canonical(spec).encode()),
            "executable": False,
        }
    except BaseException:
        shutil.rmtree(destination)
        raise


def quarantine_restored_runs(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_attempts'"
    ).fetchone():
        return
    db.execute(
        "UPDATE execution_attempts SET status='UNKNOWN', detail=? WHERE status IN ('STARTING','RUNNING')",
        ("バックアップから復元。元プロセスの停止・照合が必要",),
    )


class Coordinator:
    """The adapter must enforce authorization, environment, network and process isolation.

    This module is a lifecycle engine, not an authorization boundary. The default
    adapter rejects everything; only synthetic tests inject an implementation.
    """

    def __init__(self, store, adapter=None, *, clock=time.time, sleep=time.sleep):
        self.store, self.adapter = store, adapter or UnconfiguredAdapter()
        self.clock, self.sleep = clock, sleep
        with store.connection() as db:
            db.executescript(SCHEMA)

    def event(self, attempt, status, detail="", exit_code=None):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE execution_attempts SET status=?,detail=?,exit_code=?,finished_at=? WHERE attempt_id=?",
                (
                    status,
                    detail,
                    exit_code,
                    None if status in {"STARTING", "RUNNING"} else now(),
                    attempt,
                ),
            )
            db.execute(
                "INSERT INTO execution_events(attempt_id,observed_at,status,detail) VALUES (?,?,?,?)",
                (attempt, now(), status, detail),
            )
            db.commit()

    def list(self):
        with self.store.connection() as db:
            return [
                dict(r) for r in db.execute("SELECT * FROM execution_attempts ORDER BY started_at")
            ]

    def execute(self, spec, *, cancelled=lambda: False):
        spec = validate(spec)
        verify_sources(spec)
        fingerprint = digest(canonical(spec).encode())
        self.adapter.authorize(fingerprint, spec)
        # A single whole-spec attempt; per-run outcomes are retained in its event stream.
        attempt = str(uuid4())
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM execution_attempts WHERE status IN ('STARTING','RUNNING','UNKNOWN','COLLECTING')"
            ).fetchone():
                raise ResearchError("未完了または未照合の実行があります")
            if db.execute(
                "SELECT 1 FROM execution_attempts WHERE spec_hash=?", (fingerprint,)
            ).fetchone():
                raise ResearchError("同じ仕様の再投入はできません。新しい承認対象が必要です")
            db.execute(
                "INSERT INTO execution_attempts VALUES (?,?,?,?,?,NULL,NULL,?)",
                (attempt, fingerprint, "*", "STARTING", now(), ""),
            )
            db.commit()
        process = None
        spawn_attempted = False
        deadline = self.clock() + spec["limits"]["max_elapsed_seconds"]
        try:
            workspace = self.store.root / "execution" / attempt
            stage(spec, workspace)
            for run in spec["runs"]:
                spawn_attempted = False
                if cancelled() or self.clock() >= deadline:
                    self.event(attempt, "CANCELLED", "起動前に停止要求または期限超過")
                    return next(row for row in self.list() if row["attempt_id"] == attempt)
                # Revalidate authorization/expiry/revocation immediately before every spawn.
                self.adapter.authorize(fingerprint, spec)
                spawn_attempted = True
                process = self.adapter.spawn(spec, run, workspace)
                self.event(
                    attempt,
                    "RUNNING",
                    canonical({"run_key": run["key"], "identity": process.identity}),
                )
                while process.poll() is None:
                    if cancelled() or self.clock() >= deadline:
                        process.stop()
                        if process.poll() is None:
                            self.event(attempt, "UNKNOWN", "停止を確認できません。再投入禁止")
                        else:
                            self.event(
                                attempt, "CANCELLED", "停止要求または期限超過", process.poll()
                            )
                        return next(row for row in self.list() if row["attempt_id"] == attempt)
                    self.sleep(0.05)
                code = process.poll()
                self.event(
                    attempt, "RUNNING", canonical({"run_key": run["key"], "exit_code": code})
                )
                process = None
                if code != 0:
                    self.event(attempt, "FAILED", "条件失敗。残りの条件は未実行", code)
                    return next(row for row in self.list() if row["attempt_id"] == attempt)
            self.event(attempt, "COLLECTING", "全コマンド終了。成果物の検証は未完了", 0)
        except BaseException:
            if process is not None:
                try:
                    process.stop()
                except Exception:
                    pass
            self.event(
                attempt,
                "UNKNOWN" if spawn_attempted else "FAILED",
                "起動・実行・記録の中断。再投入前に照合が必要",
            )
            raise
        return next(row for row in self.list() if row["attempt_id"] == attempt)
