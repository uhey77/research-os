"""実験仕様（spec）の検査。"""

import re
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import (
    canonical,
    identifier,
    require_text,
)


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
        identifier(spec[key], key)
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
        key = identifier(run["key"], "run key")
        if key in keys:
            raise ResearchError("run key: 重複したIDです")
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
