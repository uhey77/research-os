"""Immutable execution proposals. Approval and execution stay disabled until OS isolation."""

import re
import subprocess
from pathlib import Path

from .store import now
from .validation import ResearchError, canonical, digest, parse_json, require_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiment_proposals (
 project_id TEXT NOT NULL, experiment_id TEXT NOT NULL, revision INTEGER NOT NULL,
 spec_hash TEXT NOT NULL, spec_json TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(project_id, experiment_id, revision)
);
"""


def integer(value, name, minimum=1):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ResearchError(f"{name}: {minimum}以上の整数が必要です")
    return value


def sha(value, name):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ResearchError(f"{name}: SHA-256を指定してください")
    return value


def validate(spec):
    required = {
        "schema_version",
        "project_id",
        "experiment_id",
        "revision",
        "question",
        "repository",
        "code_commit",
        "environment_lock_path",
        "environment_lock_sha256",
        "entrypoint",
        "inputs",
        "evaluation",
        "runs",
        "runner_profile",
        "limits",
        "network",
        "analysis",
        "experiment_retries",
        "output_directory",
    }
    if set(spec) != required:
        raise ResearchError(
            "実行仕様の必須項目不足または未知の項目: " + ", ".join(sorted(set(spec) ^ required))
        )
    if type(spec["schema_version"]) is not int or spec["schema_version"] != 2:
        raise ResearchError("実行仕様はschema_version 2が必要です")
    for key in ("project_id", "experiment_id"):
        if not isinstance(spec[key], str) or not re.fullmatch(
            "[A-Za-z0-9][A-Za-z0-9_-]{0,99}", spec[key]
        ):
            raise ResearchError(f"{key}: IDが不正です")
    integer(spec["revision"], "revision")
    require_text(spec["question"], "question")
    if not isinstance(spec["code_commit"], str) or not re.fullmatch(
        "[0-9a-f]{40}", spec["code_commit"]
    ):
        raise ResearchError("code_commit: 完全な40桁commit SHAが必要です")
    for key in ("repository", "output_directory"):
        if not Path(require_text(spec[key], key)).is_absolute():
            raise ResearchError(f"{key}: 絶対パスが必要です")
    lock = Path(require_text(spec["environment_lock_path"], "environment_lock_path"))
    if lock.is_absolute() or ".." in lock.parts:
        raise ResearchError("依存ロックはリポジトリ内の相対パスが必要です")
    sha(spec["environment_lock_sha256"], "environment_lock_sha256")
    inputs = spec["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != {"manifest", "manifest_sha256"}:
        raise ResearchError("inputs: manifestとmanifest_sha256が必要です")
    if not Path(require_text(inputs["manifest"], "manifest")).is_absolute():
        raise ResearchError("manifest: 絶対パスが必要です")
    sha(inputs["manifest_sha256"], "manifest_sha256")
    entry = spec["entrypoint"]
    if not isinstance(entry, dict) or set(entry) != {"argv"}:
        raise ResearchError("entrypoint: argvのみ指定してください")
    if not isinstance(entry["argv"], list) or not entry["argv"]:
        raise ResearchError("argv: 空ではない配列が必要です")
    for arg in entry["argv"]:
        require_text(arg, "argv")
    evaluation = spec["evaluation"]
    if not isinstance(evaluation, dict) or set(evaluation) != {
        "metric",
        "unit",
        "evaluator_revision",
        "aggregation",
    }:
        raise ResearchError("evaluation: 指標・単位・評価器の版・集計方法が必要です")
    for key, value in evaluation.items():
        require_text(value, key)
    runs = spec["runs"]
    if not isinstance(runs, list) or not runs:
        raise ResearchError("runs: 展開済みの条件が必要です")
    keys = set()
    for run in runs:
        if not isinstance(run, dict) or set(run) != {"key", "parameters", "seed"}:
            raise ResearchError("run: key, parameters, seedが必要です")
        key = require_text(run["key"], "run key")
        if key in keys or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,99}", key):
            raise ResearchError("run key: 重複または不正なIDです")
        keys.add(key)
        if not isinstance(run["parameters"], dict):
            raise ResearchError("parameters: オブジェクトが必要です")
        if run["seed"] is not None:
            integer(run["seed"], "seed", 0)
    limits = spec["limits"]
    if not isinstance(limits, dict) or set(limits) != {
        "max_parallel_runs",
        "max_runs",
        "max_elapsed_seconds",
        "paid_api_budget_jpy",
    }:
        raise ResearchError("limits: 並列数・件数・経過時間・費用上限が必要です")
    for key in limits:
        integer(limits[key], key, 0 if key == "paid_api_budget_jpy" else 1)
    if (
        limits["max_parallel_runs"] != 1
        or limits["max_runs"] != len(runs)
        or limits["paid_api_budget_jpy"] != 0
    ):
        raise ResearchError("初版は並列1、条件数と一致する件数上限、有料API予算0が必要です")
    if spec["runner_profile"] != "local-cpu":
        raise ResearchError("初版の実行先はlocal-cpuのみです")
    if spec["network"] != {"experiment_access": False, "allowed_destinations": []}:
        raise ResearchError("初版は研究プログラムのネットワーク利用に対応しません")
    if spec["analysis"] != {"enabled": False, "max_calls": 0}:
        raise ResearchError("初版のAI解析は無効にしてください")
    if type(spec["experiment_retries"]) is not int or spec["experiment_retries"] != 0:
        raise ResearchError("実験の自動再試行には対応しません")
    canonical(spec)  # Reject NaN/Infinity, including nested parameters.
    return spec


def git(repository, *args):
    try:
        proc = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repository), *args],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResearchError("固定コードの検査を実行できません") from exc
    if proc.returncode:
        raise ResearchError("指定リポジトリ・commit・依存ロックを確認できません")
    return proc.stdout


def verify_sources(spec):
    repo = Path(spec["repository"]).resolve()
    commit = spec["code_commit"]
    if git(repo, "cat-file", "-t", commit).strip() != b"commit":
        raise ResearchError("code_commitはcommitオブジェクトではありません")
    lock = git(repo, "cat-file", "blob", commit + ":" + spec["environment_lock_path"])
    if digest(lock) != spec["environment_lock_sha256"]:
        raise ResearchError("固定commitの依存ロックが一致しません")
    manifest_path = Path(spec["inputs"]["manifest"])
    raw = manifest_path.read_bytes()
    if digest(raw) != spec["inputs"]["manifest_sha256"]:
        raise ResearchError("入力manifestのハッシュが一致しません")
    manifest = parse_json(raw)
    if set(manifest) != {"files"} or not isinstance(manifest["files"], list):
        raise ResearchError("manifestはfiles配列が必要です（入力なしは空配列）")
    seen = set()
    for item in manifest["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ResearchError("入力ファイルにはpathとsha256が必要です")
        path = Path(require_text(item["path"], "input path"))
        if not path.is_absolute() or str(path.resolve()) in seen:
            raise ResearchError("入力パスは絶対パスかつ重複なしで指定してください")
        seen.add(str(path.resolve()))
        if digest(path.read_bytes()) != sha(item["sha256"], "input sha256"):
            raise ResearchError("入力ファイルのハッシュが一致しません")
    output = Path(spec["output_directory"]).resolve()
    if output == repo or repo in output.parents:
        raise ResearchError("出力先は研究リポジトリの外にしてください")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ResearchError("出力先には未使用のディレクトリを指定してください")
    return {
        "code_commit_verified": True,
        "environment_lock_verified": True,
        "input_files_verified": len(seen),
    }


class Proposals:
    def __init__(self, store):
        self.store = store

    def register(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        checks = verify_sources(spec)
        encoded = canonical(spec)
        fingerprint = digest(encoded.encode())
        with self.store.connection() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            key = (spec["project_id"], spec["experiment_id"], spec["revision"])
            old = db.execute(
                "SELECT spec_hash FROM experiment_proposals WHERE project_id=? AND experiment_id=? AND revision=?",
                key,
            ).fetchone()
            if old and old[0] != fingerprint:
                raise ResearchError(
                    "同じ実験ID・revisionの仕様は変更できません。revisionを増やしてください"
                )
            db.execute(
                "INSERT OR IGNORE INTO experiment_proposals VALUES (?,?,?,?,?,?)",
                (*key, fingerprint, encoded, now()),
            )
            db.commit()
        return {
            "created": old is None,
            "spec_hash": fingerprint,
            "status": "READY_FOR_APPROVAL",
            "checks": checks,
            "executable": False,
        }

    def list(self):
        with self.store.connection() as db:
            db.executescript(SCHEMA)
            return [
                dict(row)
                for row in db.execute("SELECT * FROM experiment_proposals ORDER BY created_at")
            ]

    def check(self, project, experiment, revision):
        row = next(
            (
                r
                for r in self.list()
                if (r["project_id"], r["experiment_id"], r["revision"])
                == (project, experiment, revision)
            ),
            None,
        )
        if not row:
            raise ResearchError("指定した実行仕様がありません")
        spec = validate(parse_json(row["spec_json"]))
        if digest(canonical(spec).encode()) != row["spec_hash"]:
            raise ResearchError("保存された実行仕様のハッシュが一致しません")
        checks = verify_sources(spec)
        return {
            "spec_hash": row["spec_hash"],
            "spec": spec,
            "checks": checks,
            "executable": False,
            "status": "BLOCKED",
            "blockers": [
                "本人承認経路とAgentのOS権限分離が未検証",
                "固定作業領域・入力隔離・ネットワーク遮断を行うRunnerが未接続",
            ],
            "planned_runs": len(spec["runs"]),
        }
