"""SQLite catalog and immutable historical evidence bundles."""

import html
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import schema
from .clock import now
from .reports import render_report
from .validation import ResearchError, canonical, digest, load_import


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    @contextmanager
    def connection(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.root / "state.sqlite3", timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            schema.apply(db)
            db.commit()
            yield db
        finally:
            db.close()

    def records(self):
        with self.connection() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT record_json FROM historical_imports ORDER BY imported_at DESC"
                )
            ]

    def latest(self, project_id, experiment_id):
        """指定した実験の最新revisionの記録を返す。未登録ならNone。"""
        with self.connection() as db:
            row = db.execute(
                "SELECT record_json FROM historical_imports WHERE project_id=? "
                "AND experiment_id=? ORDER BY revision DESC LIMIT 1",
                (project_id, experiment_id),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def import_results(self, path):
        return self.save_import(*load_import(path))

    def import_dclg(self, repository, revision=1):
        from .dclg_import import load_dclg_comparison

        return self.save_import(*load_dclg_comparison(repository, revision))

    def save_import(
        self, spec, summary, blobs, snapshot, *, execution=None, record_type="HISTORICAL_IMPORT"
    ):
        key = (spec["project_id"], spec["experiment_id"], spec["revision"])
        destination = self.root / "artifacts" / key[0] / key[1] / f"rev-{key[2]}" / snapshot
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT record_json FROM historical_imports WHERE project_id=? AND experiment_id=? AND revision=?",
                key,
            ).fetchone()
            if existing:
                record = json.loads(existing[0])
                if record["snapshot_hash"] != snapshot:
                    raise ResearchError(
                        "同じ実験ID・revisionに異なる結果があります。元の記録を残し、revisionを増やしてください"
                    )
                self.verify(record)
                return record, False
            record = {
                "spec": spec,
                "summary": summary,
                "snapshot_hash": snapshot,
                "imported_at": now(),
                "record_type": "AUTOMATED_EXECUTION" if execution else record_type,
                "approval_reference": None,
                "artifact_path": str(destination),
            }
            if execution:
                record["execution"] = execution
            blobs["summary.json"] = (canonical(summary) + "\n").encode()
            blobs["report.md"] = render_report(record).encode()
            if execution or record_type == "DAILY":
                blobs["report.html"] = (
                    '<html lang="ja"><meta charset="utf-8"><title>Research OS report</title><style>body{max-width:1000px;margin:3em auto;padding:0 1em;font:16px/1.7 sans-serif}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style><pre>'
                    + html.escape(render_report(record))
                    + "</pre></html>"
                ).encode()
            record["artifact_hashes"] = {name: digest(data) for name, data in blobs.items()}
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=destination.parent))
            try:
                for name, data in blobs.items():
                    atomic_write(staging / name, data)
                atomic_write(staging / "record.json", (canonical(record) + "\n").encode())
                # A previous process may have saved the bundle before committing SQLite.
                # Reconcile that exact bundle; never silently replace uncertain evidence.
                if destination.exists():
                    saved = json.loads((destination / "record.json").read_text())
                    if (
                        saved["snapshot_hash"] != snapshot
                        or saved["spec"] != spec
                        or saved["summary"] != summary
                    ):
                        raise ResearchError(
                            "未登録の保存結果が一致しません。手動で照合してください"
                        )
                    self.verify(saved)
                    record = saved
                else:
                    os.rename(staging, destination)
                db.execute(
                    "INSERT INTO historical_imports VALUES (?, ?, ?, ?, ?, ?)",
                    (*key, snapshot, record["imported_at"], canonical(record)),
                )
                db.commit()
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        return record, True

    def verify(self, record):
        base = Path(record["artifact_path"])
        if not base.is_relative_to(self.root / "artifacts"):
            raise ResearchError("成果物の保存先が状態ディレクトリ外です")
        for name, expected in record["artifact_hashes"].items():
            file = (base / name).resolve()
            if (
                not file.is_relative_to(base)
                or not file.is_file()
                or digest(file.read_bytes()) != expected
            ):
                raise ResearchError(f"保存済み成果物の欠損または変更を検出しました: {name}")
        if (
            not (base / "record.json").is_file()
            or json.loads((base / "record.json").read_text()) != record
        ):
            raise ResearchError("成果物のrecord.jsonと台帳が一致しません")
