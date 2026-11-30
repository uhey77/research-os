"""Consistent SQLite backups with the corresponding immutable import evidence."""

import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

from research_os.domain.models.clock import now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, digest
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.sqlite import schema
from research_os.infrastructures.sqlite.delivery_repository import quarantine_restored_deliveries
from research_os.infrastructures.sqlite.experiment_repository import quarantine_restored_runs
from research_os.infrastructures.sqlite.nightly_job_repository import quarantine_restored_jobs


def _new_destination(path):
    path = Path(path).expanduser().resolve()
    if path.exists():
        raise ResearchError(
            "保存先はまだ存在しないディレクトリを指定してください。既存データは上書きしません"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def create_backup(store, destination):
    destination = _new_destination(destination)
    if destination.is_relative_to(store.root):
        raise ResearchError("バックアップ先は状態ディレクトリの外に指定してください")
    staging = Path(tempfile.mkdtemp(prefix=".research-backup-", dir=destination.parent))
    try:
        # SQLite's backup API includes committed WAL data in a consistent snapshot.
        with store.connection() as source:
            target = sqlite3.connect(staging / "state.sqlite3")
            try:
                source.backup(target)
                nightly_rows = list(
                    target.execute("SELECT job_id, attempt_token FROM nightly_jobs")
                )
                records = [
                    json.loads(row[0])
                    for row in target.execute("SELECT record_json FROM historical_imports")
                ]
            finally:
                target.close()
        checksums = {"state.sqlite3": digest((staging / "state.sqlite3").read_bytes())}
        for record in records:
            store.verify(record)
            base = Path(record["artifact_path"])
            relative = base.relative_to(store.root)
            for name in (*record["artifact_hashes"], "record.json"):
                data = (base / name).read_bytes()
                if (
                    name in record["artifact_hashes"]
                    and digest(data) != record["artifact_hashes"][name]
                ):
                    raise ResearchError("バックアップ中に成果物が変更されました")
                target_path = relative / name
                atomic_write(staging / target_path, data)
                checksums[str(target_path)] = digest(data)
        # Preserve controller-owned night logs/reviews; private working clones are not backups.
        nightly_size = 0
        for job_id, token in nightly_rows:
            folders = [store.root / "nightly" / job_id]
            if token:
                folders.append(folders[0] / token)
            for folder in folders:
                if not folder.exists():
                    continue
                if not folder.resolve().is_relative_to(store.root / "nightly"):
                    raise ResearchError("夜間記録の保存先が状態ディレクトリ外です")
                for file in folder.iterdir():
                    if file.name == "workspace" or file.is_dir():
                        continue
                    if file.is_symlink() or not file.is_file():
                        raise ResearchError("夜間記録に通常ファイル以外があります")
                    nightly_size += file.stat().st_size
                    if nightly_size > 128 * 1024 * 1024:
                        raise ResearchError("夜間ログのバックアップ上限128MiBを超えました")
                    data = file.read_bytes()
                    relative = file.relative_to(store.root)
                    atomic_write(staging / relative, data)
                    checksums[str(relative)] = digest(data)
        manifest = {
            "format_version": 1,
            "created_at": now(),
            "original_root": str(store.root),
            "imports": len(records),
            "files": checksums,
        }
        atomic_write(staging / "backup.json", (canonical(manifest) + "\n").encode())
        os.rename(staging, destination)
        return {"backup": str(destination), "imports": len(records)}
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def restore_backup(source, destination):
    source = Path(source).expanduser().resolve(strict=True)
    destination = _new_destination(destination)
    manifest = json.loads((source / "backup.json").read_text())
    if manifest.get("format_version") != 1 or "state.sqlite3" not in manifest.get("files", {}):
        raise ResearchError("対応していないバックアップ形式です")
    if destination.is_relative_to(source):
        raise ResearchError("復元先はバックアップの外に指定してください")
    staging = Path(tempfile.mkdtemp(prefix=".research-restore-", dir=destination.parent))
    try:
        for name, expected in manifest["files"].items():
            relative = Path(name)
            original = (source / relative).resolve()
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or not original.is_relative_to(source)
            ):
                raise ResearchError("バックアップに範囲外のファイル参照があります")
            data = original.read_bytes()
            if digest(data) != expected:
                raise ResearchError(f"バックアップの欠損または変更を検出しました: {name}")
            atomic_write(staging / relative, data)
        db = sqlite3.connect(staging / "state.sqlite3")
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ResearchError("バックアップDBの整合性検査に失敗しました")
            # 古い版のバックアップにない台帳も作成してから、未完了の状態を隔離する。
            schema.apply(db)
            records = [
                json.loads(row[0])
                for row in db.execute("SELECT record_json FROM historical_imports")
            ]
            if len(records) != manifest["imports"]:
                raise ResearchError("バックアップの件数が一致しません")
            for record in records:
                relative = Path(record["artifact_path"]).relative_to(
                    Path(manifest["original_root"])
                )
                if ".." in relative.parts or relative.parts[0] != "artifacts":
                    raise ResearchError("成果物の保存場所が不正です")
                old_record = json.loads((staging / relative / "record.json").read_text())
                if old_record != record:
                    raise ResearchError("バックアップの台帳と成果物が一致しません")
                # Verify the copied evidence before rebasing references to the final location.
                for name, expected in record["artifact_hashes"].items():
                    evidence = (staging / relative / name).resolve()
                    if (
                        not evidence.is_relative_to(staging / relative)
                        or digest(evidence.read_bytes()) != expected
                    ):
                        raise ResearchError("復元した成果物のハッシュが一致しません")
                record["artifact_path"] = str(destination / relative)
                atomic_write(
                    staging / relative / "record.json", (canonical(record) + "\n").encode()
                )
                spec = record["spec"]
                db.execute(
                    "UPDATE historical_imports SET record_json=? WHERE project_id=? AND experiment_id=? AND revision=?",
                    (
                        canonical(record),
                        spec["project_id"],
                        spec["experiment_id"],
                        spec["revision"],
                    ),
                )
            quarantine_restored_deliveries(db)
            quarantine_restored_runs(db)
            quarantine_restored_jobs(db)
            for job_id, raw_result in db.execute(
                "SELECT job_id,result_json FROM nightly_jobs"
            ).fetchall():
                result = json.loads(raw_result)
                if "directory" in result:
                    relative = Path(result["directory"]).relative_to(
                        Path(manifest["original_root"])
                    )
                    if ".." in relative.parts or relative.parts[0] != "nightly":
                        raise ResearchError("夜間ジョブの成果物参照が不正です")
                    result["directory"] = str(destination / relative)
                if "daily" in result:
                    report = Path(result["daily"]["report"]).relative_to(
                        Path(manifest["original_root"])
                    )
                    if ".." in report.parts or report.parts[0] != "artifacts":
                        raise ResearchError("Dailyの成果物参照が不正です")
                    result["daily"]["report"] = str(destination / report)
                db.execute(
                    "UPDATE nightly_jobs SET result_json=? WHERE job_id=?",
                    (canonical(result), job_id),
                )
            db.commit()
        finally:
            db.close()
        os.rename(staging, destination)
        return {"restored": str(destination), "imports": len(records)}
    finally:
        if staging.exists():
            shutil.rmtree(staging)
