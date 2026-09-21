"""Local-only CLI. No execution or external writes are enabled."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from .backup import create_backup, restore_backup
from .discovery import discover_dclg
from .reports import render_context
from .store import Store, atomic_write, now
from .validation import ResearchError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="researchctl", description="Research OS：既存結果の記録")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("RESEARCH_OS_STATE_DIR", "~/.local/share/research-os")),
        help="Git管理外の保存先（既定: ~/.local/share/research-os）",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="実行・通信せず実装状況と未設定項目を表示")
    discover = commands.add_parser("discover-dclg", help="研究コードを実行せずDCLGの既存結果を探す")
    discover.add_argument("repository", type=Path)
    importer = commands.add_parser(
        "import-results", help="正規化したJSON形式の過去の結果を取り込む"
    )
    importer.add_argument("manifest", type=Path)
    dclg = commands.add_parser(
        "import-dclg-unit-comparison", help="2026-09-20の保存済みDCLG比較4条件を取り込む"
    )
    dclg.add_argument("repository", type=Path)
    dclg.add_argument("--revision", type=int, default=1)
    commands.add_parser("status", help="ローカルの取り込み履歴を表示")
    commands.add_parser("verify", help="保存済み成果物のハッシュを検査")
    backup = commands.add_parser("backup", help="SQLiteと対応する出典・レポートをバックアップ")
    backup.add_argument("destination", type=Path)
    restore = commands.add_parser("restore", help="バックアップを未作成のstate-dirへ復元")
    restore.add_argument("source", type=Path)
    context = commands.add_parser("context", help="研究相談用の文脈を生成")
    context.add_argument("action", choices=["build"])
    args = parser.parse_args(argv)
    store = Store(args.state_dir)
    try:
        if args.command == "discover-dclg":
            result = discover_dclg(args.repository)
        elif args.command == "doctor":
            result = {
                "python": sys.version.split()[0],
                "state_dir": str(store.root),
                "historical_import": "available",
                "research_repository": "未設定",
                "notion": "未設定",
                "slack": "未設定",
                "github_publish": "未設定",
                "execution": "未実装・無効",
                "approval_boundary": "未検証",
                "background_analysis": "無効",
                "external_writes": "無効",
            }
        elif args.command == "backup":
            result = create_backup(store, args.destination)
        elif args.command == "restore":
            result = restore_backup(args.source, store.root)
        elif args.command in ("import-results", "import-dclg-unit-comparison"):
            if args.command == "import-results":
                record, created = store.import_results(args.manifest)
            else:
                record, created = store.import_dclg(args.repository, args.revision)
            result = {
                "created": created,
                "record_type": record["record_type"],
                "validation_status": record["summary"]["validation_status"],
                "report": str(Path(record["artifact_path"]) / "report.md"),
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if record["summary"]["validation_status"] == "VALID" else 2
        else:
            records = store.records()
            if args.command == "status":
                result = [
                    {
                        "project_id": r["spec"]["project_id"],
                        "experiment_id": r["spec"]["experiment_id"],
                        "revision": r["spec"]["revision"],
                        "record_type": r["record_type"],
                        "validation_status": r["summary"]["validation_status"],
                        "imported_at": r["imported_at"],
                        "external_sync": "未実施",
                    }
                    for r in records
                ]
            else:
                for record in records:
                    store.verify(record)
                if args.command == "verify":
                    result = {"verified_imports": len(records)}
                else:
                    path = store.root / "context" / "latest.md"
                    atomic_write(path, render_context(records, now()).encode())
                    result = {"context": str(path)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ResearchError, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
