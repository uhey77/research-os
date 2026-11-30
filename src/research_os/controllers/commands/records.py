"""記録の取り込み・検査・バックアップ・研究相談用の文脈。"""

from pathlib import Path

from research_os import research
from research_os.controllers.commands.common import use
from research_os.domain.models.clock import now
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.errors import ResearchError
from research_os.domain.services.git_reader import IGitReader
from research_os.domain.services.reports import render_context
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.research.base import StudyPorts
from research_os.usecase.delivery.sync import (
    SyncAfterImport,
)


def add_records(commands):
    importer = commands.add_parser(
        "import-results", help="正規化したJSON形式の過去の結果を取り込む"
    )
    importer.add_argument("manifest", type=Path)
    importer.set_defaults(
        handler=lambda store, args: _imported(store, *store.import_results(args.manifest)),
        exit_code=_import_exit_code,
    )
    _add_studies(commands)
    commands.add_parser("status", help="ローカルの取り込み履歴を表示").set_defaults(handler=status)
    commands.add_parser("verify", help="保存済み成果物のハッシュを検査").set_defaults(
        handler=lambda store, args: {"verified_imports": len(_verified_records(store))}
    )
    backup = commands.add_parser("backup", help="SQLiteと対応する出典・レポートをバックアップ")
    backup.add_argument("destination", type=Path)
    backup.set_defaults(handler=lambda store, args: create_backup(store, args.destination))
    restore = commands.add_parser("restore", help="バックアップを未作成のstate-dirへ復元")
    restore.add_argument("source", type=Path)
    restore.set_defaults(handler=lambda store, args: restore_backup(args.source, store.root))
    context = commands.add_parser("context", help="研究相談用の文脈を生成")
    context.add_argument("action", choices=["build"])
    context.set_defaults(handler=build_context)


def _add_studies(commands):
    study = commands.add_parser("study", help="研究固有の結果の探索・取り込み")
    projects = study.add_subparsers(dest="project_id", required=True, metavar="PROJECT_ID")
    for project_id, definition in research.STUDIES.items():
        project = projects.add_parser(project_id, help=definition.title)
        actions = project.add_subparsers(dest="study_action", required=True)
        for command in definition.commands:
            action = actions.add_parser(command.name, help=command.help)
            command.add_arguments(action)
            if command.imports_result:
                action.set_defaults(
                    handler=lambda store, args, run=command.run: _imported(
                        store, *store.save_import(*run(args, _study_ports(store)))
                    ),
                    exit_code=_import_exit_code,
                )
            else:
                action.set_defaults(
                    handler=lambda store, args, run=command.run: run(args, _study_ports(store))
                )


def _study_ports(store):
    return StudyPorts(git=use(store, IGitReader))


def _imported(store, record, created):
    result = {
        "created": created,
        "record_type": record["record_type"],
        "validation_status": record["summary"]["validation_status"],
        "report": str(Path(record["artifact_path"]) / "report.md"),
    }
    try:
        result["sync"] = use(store, SyncAfterImport).execute(record)
    except ResearchError, OSError, ValueError, KeyError:
        result["sync"] = {
            "status": "PENDING",
            "note": "ローカル保存済み。同期設定・配送台帳を確認してください",
        }
    return result


def _import_exit_code(result):
    if result["sync"]["status"] not in {"DONE", "NOT_CONFIGURED", "UNSUPPORTED_FORMAT"}:
        return 3
    return 0 if result["validation_status"] == "VALID" else 2


def _verified_records(store):
    records = store.records()
    for record in records:
        store.verify(record)
    return records


def status(store, args):
    deliveries = use(store, IDeliveryQueryService).find_all()
    return [
        {
            "project_id": r["spec"]["project_id"],
            "experiment_id": r["spec"]["experiment_id"],
            "revision": r["spec"]["revision"],
            "record_type": r["record_type"],
            "validation_status": r["summary"]["validation_status"],
            "imported_at": r["imported_at"],
            "external_sync": [
                {
                    "destination": d["destination"],
                    "status": d["status"],
                    "event_id": d["event_id"],
                }
                for d in deliveries
                if (d["project_id"], d["experiment_id"], d["revision"])
                == (r["spec"]["project_id"], r["spec"]["experiment_id"], r["spec"]["revision"])
            ],
        }
        for r in store.records()
    ]


def build_context(store, args):
    records = _verified_records(store)
    path = store.root / "context" / "latest.md"
    atomic_write(
        path, render_context(records, now(), use(store, IDeliveryQueryService).find_all()).encode()
    )
    return {"context": str(path)}
