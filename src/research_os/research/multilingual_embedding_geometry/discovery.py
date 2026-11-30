"""研究リポジトリ内の実験メモとmanifestを探す。研究コードはimport・実行しない。"""

import csv
import io
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import digest, parse_json


def discover(repository):
    root = Path(repository).expanduser().resolve(strict=True)
    # src/dclg は研究コードのPythonパッケージ名。
    if not (root / "src/dclg").is_dir():
        raise ResearchError(
            "src/dclgがありません。multilingual-embedding-geometryの研究リポジトリを指定してください"
        )
    logs = []
    for path in sorted((root / "experiments/logbook").glob("*.md"), reverse=True):
        if not path.resolve().is_relative_to(root):
            continue
        title = next(
            (line[2:].strip() for line in path.read_text().splitlines() if line.startswith("# ")),
            path.stem,
        )
        logs.append({"path": str(path.relative_to(root)), "title": title})
    candidates = []
    # Narrow discovery to scientific manifests, excluding slides, caches and model weights.
    for path in sorted((root / "artifacts").glob("massive_*/**/*manifest.json")):
        if not path.resolve().is_relative_to(root):
            continue
        item = {"manifest": str(path.relative_to(root)), "issues": []}
        try:
            data = path.read_bytes()
            manifest = parse_json(data)
            item["sha256"] = digest(data)
            fields = (
                "model_key",
                "embedding_key",
                "centroid_split",
                "retrieval_query_split",
                "retrieval_target_split",
                "candidate_scope",
                "centroid_normalization",
            )
            item["conditions"] = {key: manifest[key] for key in fields if key in manifest}
            # An absent old normalization field is unknown here, not silently inferred.
            item["conditions"].setdefault("centroid_normalization", None)
            outputs = manifest.get("outputs", {})
            counts = manifest.get("row_counts", {})
            item["outputs"] = []
            if not isinstance(outputs, dict) or not isinstance(counts, dict):
                raise ResearchError("outputs/row_countsがオブジェクトではありません")
            for label, name in outputs.items():
                if not isinstance(name, str):
                    item["issues"].append(f"{label}: 出力パス形式が未対応です")
                    continue
                file = (path.parent / name).resolve()
                output = {"label": label, "declared_path": name}
                if Path(name).is_absolute() or not file.is_relative_to(root):
                    item["issues"].append(f"{label}: リポジトリ外の参照です")
                    continue
                output["exists"] = file.exists()
                output["kind"] = "directory" if file.is_dir() else "file"
                if not file.exists():
                    item["issues"].append(f"{label}: ファイルがありません")
                elif file.is_file() and file.suffix == ".csv":
                    csv_bytes = file.read_bytes()
                    reader = csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig")))
                    output["columns"] = next(reader, [])
                    output["rows"] = sum(1 for _ in reader)
                    output["sha256"] = digest(csv_bytes)
                    if label in counts and output["rows"] != counts[label]:
                        item["issues"].append(f"{label}: manifestの行数と一致しません")
                item["outputs"].append(output)
        except (OSError, ValueError, csv.Error) as exc:
            item["issues"].append(str(exc))
        candidates.append(item)
    return {
        "repository": str(root),
        "operation": "READ_ONLY_DISCOVERY",
        "limitations": "ファイル探索とCSV行数照合のみ。実行成功・数値の正しさ・承認は証明しません。",
        "logbooks": logs,
        "candidates": candidates,
    }
