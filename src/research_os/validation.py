"""Validate a normalized historical import without inventing missing evidence."""

import hashlib
import json
import math
import re
import statistics
from pathlib import Path
from typing import TypedDict


class ResearchError(ValueError):
    pass


class RunResult(TypedDict):
    run_id: str
    condition: str
    value: int | float | None
    valid: bool
    errors: list[str]
    source_path: str
    source_sha256: str | None
    evidence: str | None


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parse_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ResearchError(f"JSONのキーが重複しています: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(data, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as exc:
        raise ResearchError(f"JSONを読み込めません: {exc}") from exc
    if not isinstance(value, dict):
        raise ResearchError("JSONの最上位はオブジェクトにしてください")
    return value


def require_text(value, label):
    if not isinstance(value, str) or not value.strip() or "<" in value or ">" in value:
        raise ResearchError(f"{label}: 空欄・未設定のプレースホルダーは使えません")
    return value


def identifier(value, label):
    require_text(value, label)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ResearchError(f"{label}: 英数字・ハイフン・アンダースコアの80文字以内にしてください")
    return value


def load_import(path):
    path = Path(path).resolve(strict=True)
    raw = path.read_bytes()
    spec = parse_json(raw)
    if type(spec.get("schema_version")) is not int or spec["schema_version"] != 1:
        raise ResearchError("取り込み形式のschema_versionは1です（実行仕様とは別形式です）")
    for field in ("project_id", "experiment_id"):
        identifier(spec.get(field), field)
    if type(spec.get("revision")) is not int or spec["revision"] < 1:
        raise ResearchError("revisionは1以上の整数にしてください")
    require_text(spec.get("question"), "question")
    evaluation = spec.get("evaluation")
    if not isinstance(evaluation, dict):
        raise ResearchError("evaluationが必要です")
    for field in ("metric", "unit", "evaluator_revision", "comparison_group"):
        require_text(evaluation.get(field), f"evaluation.{field}")
    if evaluation.get("aggregation") not in {"mean", "none"}:
        raise ResearchError(
            "aggregationはmean（平均）またはnone（条件別・集計なし）を指定してください"
        )
    runs = spec.get("runs")
    if not isinstance(runs, list) or not runs:
        raise ResearchError("予定条件をすべて含むrunsが必要です")
    seen = set()
    blobs = {"import.json": raw}
    results: list[RunResult] = []
    for run in runs:
        if not isinstance(run, dict):
            raise ResearchError("runsの各要素はオブジェクトにしてください")
        run_id = identifier(run.get("run_id"), "run_id")
        if run_id in seen:
            raise ResearchError(f"run_idが重複しています: {run_id}")
        seen.add(run_id)
        require_text(run.get("condition"), f"{run_id}.condition")
        relative = require_text(run.get("metrics_file"), f"{run_id}.metrics_file")
        source = (path.parent / relative).resolve()
        if Path(relative).is_absolute() or not source.is_relative_to(path.parent):
            raise ResearchError(
                f"{run_id}: metrics_fileは取り込みファイルと同じディレクトリ内の相対パスにしてください"
            )
        errors = []
        value = None
        source_hash = None
        evidence = None
        if not source.is_file():
            errors.append("指標ファイルがありません")
        else:
            data = source.read_bytes()
            source_hash = digest(data)
            evidence = f"runs/{run_id}/metrics.json"
            blobs[evidence] = data
            try:
                metrics = parse_json(data)
                for field in ("metric", "unit", "evaluator_revision", "comparison_group"):
                    if metrics.get(field) != evaluation[field]:
                        errors.append(f"{field}が指定した評価条件と一致しません")
                candidate = metrics.get("value")
                try:
                    finite = type(candidate) in (int, float) and math.isfinite(candidate)
                except OverflowError:
                    finite = False
                if not finite:
                    errors.append(
                        "valueは有限の数値である必要があります（bool・欠測・NaN・無限値は不可）"
                    )
                else:
                    value = candidate
            except ResearchError as exc:
                errors.append(str(exc))
        results.append(
            {
                "run_id": run_id,
                "condition": run["condition"],
                "value": value,
                "valid": not errors,
                "errors": errors,
                "source_path": str(source),
                "source_sha256": source_hash,
                "evidence": evidence,
            }
        )
    valid = all(run["valid"] for run in results)
    mean = None
    if valid and evaluation["aggregation"] == "mean":
        values: list[int | float] = []
        for result in results:
            numeric_value = result["value"]
            if numeric_value is None:
                raise ResearchError("検査済みのrunに数値がありません")
            values.append(numeric_value)
        try:
            mean = statistics.mean(values)
            if not math.isfinite(mean):
                raise OverflowError
        except OverflowError, ValueError:
            raise ResearchError("集計結果が有限の数値として表現できません") from None
    summary = {
        "validation_status": "VALID" if valid else "INVALID",
        "planned_runs": len(runs),
        "valid_runs": sum(run["valid"] for run in results),
        "aggregation": evaluation["aggregation"],
        "value": mean,
        "evaluation": evaluation,
        "runs": results,
    }
    # Include every original byte sequence, including the manifest and invalid files.
    snapshot = digest(canonical({name: digest(data) for name, data in blobs.items()}).encode())
    return spec, summary, blobs, snapshot
