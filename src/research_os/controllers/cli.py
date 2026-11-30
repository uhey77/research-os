"""Research records and explicitly invoked outbound delivery.

各サブコマンドは `handler(store, args) -> result` を parser に登録し、
必要なら `exit_code(result) -> int` で終了コードの判定を差し替える。
"""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from research_os import research
from research_os.controllers.container import build_container
from research_os.domain.models.clock import now
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.repository import IProposalQueryRepository
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.services.git_reader import IGitReader
from research_os.domain.services.reports import render_context
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.git import task_repository
from research_os.infrastructures.launchd import daily_launchd, nightly_launchd
from research_os.infrastructures.notion.notion_http import configure as configure_notion
from research_os.infrastructures.slack import slack_api
from research_os.infrastructures.slack.slack import configure
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.infrastructures.sqlite.store import Store
from research_os.research.base import StudyPorts
from research_os.usecase.daily.daily import BuildDaily
from research_os.usecase.daily.morning_report import morning_text
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.recover_deliveries import RecoverDeliveries
from research_os.usecase.delivery.resolve_delivery import ResolveDelivery
from research_os.usecase.delivery.retry_delivery import RetryDelivery
from research_os.usecase.delivery.send_to_slack import SendToSlack
from research_os.usecase.delivery.sync import (
    ConfigureImmediateSync,
    NotifySlack,
    PrepareSync,
    SyncAfterImport,
)
from research_os.usecase.experiments.autonomy import (
    AutonomyStatus,
    CollectExperiment,
    ConfigureAutonomy,
    ExecuteExperiment,
    ReconcileExperiment,
)
from research_os.usecase.experiments.check_proposal import CheckProposal
from research_os.usecase.experiments.register_proposal import RegisterProposal
from research_os.usecase.nightly.cancel_nightly_job import CancelNightlyJob
from research_os.usecase.nightly.cloud_bridge import ResolveCloudJob, RunCloudJob
from research_os.usecase.nightly.cloud_poll import PollCloudJobs
from research_os.usecase.nightly.codex_runner import ReportNightlyJob, RunNightlyJob
from research_os.usecase.nightly.intake import EnqueueCloudJob, ManageCloudJob
from research_os.usecase.nightly.recover_nightly_jobs import RecoverNightlyJobs
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob
from research_os.usecase.nightly.resolve_nightly_job import ResolveNightlyJob
from research_os.usecase.nightly.revise_nightly_job import ReviseNightlyJob

# 長時間の処理（自動実験・Daily・夜間ジョブ）で「完了していない」とみなす状態。
UNFINISHED = {"FAILED", "CANCELLED", "UNKNOWN", "HELD", "FINISH_PENDING", "BLOCKED"}
UNFINISHED_LOCAL = {"FAILED", "CANCELLED", "UNKNOWN", "HELD"}


def _use(store, cls):
    """ユースケース・読み取り用リポジトリを、組み立ての場所から取り出す。"""
    return build_container(store).get(cls)


def main(argv=None):
    args = build_parser().parse_args(argv)
    store = Store(args.state_dir)
    try:
        result = args.handler(store, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return args.exit_code(result)
    except (ResearchError, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


def build_parser():
    parser = argparse.ArgumentParser(prog="researchctl", description="Research OS：既存結果の記録")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("RESEARCH_OS_STATE_DIR", "~/.local/share/research-os")),
        help="Git管理外の保存先（既定: ~/.local/share/research-os）",
    )
    parser.set_defaults(exit_code=lambda result: 0)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="実行・通信せず実装状況と未設定項目を表示").set_defaults(
        handler=doctor
    )
    _add_records(commands)
    _add_delivery(commands)
    _add_execution(commands)
    _add_nightly(commands)
    return parser


def doctor(store, args):
    return {
        "python": sys.version.split()[0],
        "state_dir": str(store.root),
        "historical_import": "available",
        "outbox": "配送台帳・Notion保存確認後のSlack通知に対応",
        "research_repository": "未設定",
        "notion": "HTTP同期対応・認証設定は接続時に確認",
        "slack": "Webhook送信対応・設定は送信時に確認",
        "github_publish": "未設定",
        "execution": "Docker実行対応。autonomy statusで有効化・実行履歴を確認",
        "approval_boundary": "自動実行は設定済み範囲と予算を確認。Agentと設定管理者の権限分離は保証しない",
        "background_analysis": "nightly runで明示起動。cloud-runで受付APIへ接続可能。cloud-pollとlaunchd設定生成に対応。常駐の有効化は別途必要",
        "external_writes": "明示送信・登録直後同期を設定した場合に有効",
    }


# --- 記録の取り込み・検査 ---------------------------------------------------


def _add_records(commands):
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
    return StudyPorts(git=_use(store, IGitReader))


def _imported(store, record, created):
    result = {
        "created": created,
        "record_type": record["record_type"],
        "validation_status": record["summary"]["validation_status"],
        "report": str(Path(record["artifact_path"]) / "report.md"),
    }
    try:
        result["sync"] = _use(store, SyncAfterImport).execute(record)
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
    deliveries = _use(store, IDeliveryQueryService).find_all()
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
        path, render_context(records, now(), _use(store, IDeliveryQueryService).find_all()).encode()
    )
    return {"context": str(path)}


# --- 配送（outbox・Notion・Slack・同期） -----------------------------------


def _add_delivery(commands):
    outbox = commands.add_parser("outbox", help="ローカルの送信待ち・配送状態を管理（通信なし）")
    actions = outbox.add_subparsers(dest="outbox_action", required=True)
    enqueue = actions.add_parser("enqueue", help="指定実験の最新版を送信待ちとして登録")
    enqueue.add_argument("project_id")
    enqueue.add_argument("experiment_id")
    enqueue.add_argument("--destination", required=True, help="例: notion:research-home")
    enqueue.set_defaults(
        handler=lambda store, args: _use(store, EnqueueDelivery).execute(
            args.project_id, args.experiment_id, args.destination
        )
    )
    actions.add_parser("list", help="送信内容・配送履歴を確認").set_defaults(
        handler=lambda store, args: _use(store, IDeliveryQueryService).find_all()
    )
    actions.add_parser("recover", help="期限切れの配送試行をUNKNOWNにする").set_defaults(
        handler=lambda store, args: _use(store, RecoverDeliveries).execute()
    )
    retry = actions.add_parser("retry", help="未配送が確認されたFAILEDを再試行待ちにする")
    retry.add_argument("event_id")
    retry.set_defaults(
        handler=lambda store, args: _use(store, RetryDelivery).execute(args.event_id)
    )
    resolve = actions.add_parser("resolve", help="旧送信処理を停止し、外部で照合した結果を記録")
    resolve.add_argument("event_id")
    resolve.add_argument("--outcome", choices=["SUCCEEDED", "FAILED"], required=True)
    resolve.add_argument(
        "--note", required=True, help="送信処理の停止確認と照合の根拠。秘密情報禁止"
    )
    resolve.add_argument("--external-id", help="配送成功を確認したページ・メッセージID")
    resolve.set_defaults(
        handler=lambda store, args: _use(store, ResolveDelivery).execute(
            args.event_id, args.outcome, args.note, args.external_id
        )
    )

    notion = commands.add_parser("notion", help="Notion向け送信データの準備と認証設定")
    notion_actions = notion.add_subparsers(dest="notion_action", required=True)
    exporter = notion_actions.add_parser("export")
    exporter.add_argument("project_id")
    exporter.add_argument("experiment_id")
    exporter.add_argument("--destination", required=True)
    exporter.add_argument("--data-source-id", required=True)
    exporter.add_argument("--research-page-id", required=True, help="関連づける研究ページのID")
    exporter.set_defaults(
        handler=lambda store, args: _use(store, ExportToNotion).execute(
            args.project_id,
            args.experiment_id,
            args.destination,
            args.data_source_id,
            args.research_page_id,
        )
    )
    credentials = notion_actions.add_parser("configure", help="Notion認証を非表示入力で保存")
    credentials.add_argument("--data-source-id", required=True)
    credentials.set_defaults(
        handler=lambda store, args: configure_notion(store, args.data_source_id)
    )

    slack = commands.add_parser("slack", help="Slack Webhookを設定・明示送信")
    slack_actions = slack.add_subparsers(dest="slack_action", required=True)
    setup = slack_actions.add_parser("configure", help="Webhookを非表示入力で保存")
    setup.add_argument("--destination", required=True)
    setup.add_argument("--team-id", required=True)
    setup.add_argument("--channel-id", required=True)
    setup.set_defaults(
        handler=lambda store, args: configure(
            store, args.destination, args.team_id, args.channel_id
        )
    )
    sender = slack_actions.add_parser("send", help="送信待ちを最大1件投稿（通信あり）")
    sender.add_argument("--destination", required=True)
    sender.set_defaults(
        handler=lambda store, args: _use(store, SendToSlack).execute(args.destination)
    )
    tokens = slack_actions.add_parser(
        "daily-configure", help="Slack Daily用のBot・Appトークンを非表示入力で保存（通信あり）"
    )
    tokens.add_argument("--team-id", required=True)
    tokens.set_defaults(handler=lambda store, args: slack_api.configure_tokens(store, args.team_id))
    preview = slack_actions.add_parser(
        "daily-morning-preview", help="指定日の朝の報告の本文を表示（投稿しない）"
    )
    preview.add_argument("--day", required=True, help="YYYY-MM-DD（JST）")
    preview.add_argument("--project-id", required=True)
    preview.set_defaults(handler=morning_preview)
    daily_launch = slack_actions.add_parser(
        "daily-launchd-write", help="Slack Daily常駐のlaunchd設定を生成（登録はしない）"
    )
    daily_launch.add_argument("--config", type=Path, required=True)
    daily_launch.add_argument("--bridge-config", type=Path, required=True)
    daily_launch.add_argument("--intake-token-file", type=Path, required=True)
    daily_launch.add_argument("--output", type=Path, required=True)
    daily_launch.add_argument("--codex", default="codex")
    daily_launch.set_defaults(
        handler=lambda store, args: daily_launchd.launchd_write(
            store,
            args.config,
            args.bridge_config,
            args.intake_token_file,
            args.output,
            codex=args.codex,
        )
    )

    sync = commands.add_parser("sync", help="Notion保存とSlack通知を連携")
    sync_actions = sync.add_subparsers(dest="sync_action", required=True)
    plan = sync_actions.add_parser("prepare", help="未同期結果を準備（通信なし）")
    plan.add_argument("--notion-destination", required=True)
    plan.add_argument("--data-source-id", required=True)
    plan.add_argument("--research-page-id", required=True)
    plan.add_argument("--slack-destination", required=True)
    plan.set_defaults(
        handler=lambda store, args: _use(store, PrepareSync).execute(
            args.notion_destination,
            args.data_source_id,
            args.research_page_id,
            args.slack_destination,
        )
    )
    notification = sync_actions.add_parser("notify", help="Notion保存確認済みの結果を通知")
    notification.add_argument("event_id")
    notification.add_argument("--notion-destination", required=True)
    notification.set_defaults(
        handler=lambda store, args: _use(store, NotifySlack).execute(
            args.event_id, args.notion_destination
        )
    )
    immediate = sync_actions.add_parser("enable-immediate", help="対応形式の登録直後同期を有効化")
    immediate.add_argument("--notion-destination", required=True)
    immediate.add_argument("--data-source-id", required=True)
    immediate.add_argument("--research-page-id", required=True)
    immediate.add_argument("--slack-destination", required=True)
    immediate.set_defaults(
        handler=lambda store, args: _use(store, ConfigureImmediateSync).execute(
            args.notion_destination,
            args.data_source_id,
            args.research_page_id,
            args.slack_destination,
        )
    )
    retry_sync = sync_actions.add_parser("run", help="既存結果の同期を再開（UNKNOWNは再送しない）")
    retry_sync.add_argument("project_id")
    retry_sync.add_argument("experiment_id")
    retry_sync.set_defaults(handler=sync_latest)
    sync_actions.add_parser("disable-immediate", help="登録直後の同期を停止").set_defaults(
        handler=lambda store, args: _disable(store, "immediate-sync.json")
    )


def sync_latest(store, args):
    record = store.latest(args.project_id, args.experiment_id)
    if record is None:
        raise ResearchError("取り込み済みの実験がありません")
    return _use(store, SyncAfterImport).execute(record)


def _disable(store, name):
    (store.root / name).unlink(missing_ok=True)
    return {"enabled": False}


# --- 実験の実行候補・自動実験・Daily ---------------------------------------


def _add_execution(commands):
    experiment = commands.add_parser(
        "experiment", help="固定した実行候補を保存・検査（実験は起動しない）"
    )
    exp_actions = experiment.add_subparsers(dest="experiment_action", required=True)
    registration = exp_actions.add_parser("register")
    registration.add_argument("spec_file", type=Path)
    registration.set_defaults(
        handler=lambda store, args: _use(store, RegisterProposal).execute(args.spec_file)
    )
    exp_actions.add_parser("list").set_defaults(
        handler=lambda store, args: [
            p.to_dict() for p in _use(store, IProposalQueryRepository).find_all()
        ]
    )
    preflight = exp_actions.add_parser("check")
    preflight.add_argument("project_id")
    preflight.add_argument("experiment_id")
    preflight.add_argument("--revision", type=int, required=True)
    preflight.set_defaults(
        handler=lambda store, args: _use(store, CheckProposal).execute(
            args.project_id, args.experiment_id, args.revision
        ),
        exit_code=lambda result: 0 if result["executable"] else 3,
    )

    autonomous = commands.add_parser("autonomy", help="隔離した実験の実行・自動収集")
    autonomous.set_defaults(exit_code=_operation_exit_code)
    auto_actions = autonomous.add_subparsers(dest="autonomy_action", required=True)
    auto_setup = auto_actions.add_parser("configure", help="明示した範囲の自動実験を有効にする")
    auto_setup.add_argument("--repository", required=True, type=Path)
    auto_setup.add_argument("--project-id", required=True)
    auto_setup.add_argument("--image", required=True, help="ローカルDockerイメージのsha256 ID")
    auto_setup.add_argument("--daily-seconds", required=True, type=int)
    auto_setup.add_argument("--cpus", type=int, default=2)
    auto_setup.add_argument("--memory", default="2g")
    auto_setup.set_defaults(
        handler=lambda store, args: _use(store, ConfigureAutonomy).execute(
            args.repository,
            args.project_id,
            args.image,
            args.daily_seconds,
            args.cpus,
            args.memory,
        )
    )
    auto_actions.add_parser("status").set_defaults(
        handler=lambda store, args: _use(store, AutonomyStatus).execute()
    )
    auto_actions.add_parser(
        "disable", help="今後の自動実験起動を無効化（実行中は別途停止）"
    ).set_defaults(handler=lambda store, args: _disable(store, "autonomy.json"))
    auto_run = auto_actions.add_parser("run", help="固定仕様を実行して結果を自動収集・同期")
    auto_run.add_argument("spec_file", type=Path)
    auto_run.set_defaults(
        handler=lambda store, args: _use(store, ExecuteExperiment).execute(args.spec_file)
    )
    auto_collect = auto_actions.add_parser("collect", help="正常終了した実験の収集・同期を再開")
    auto_collect.add_argument("attempt_id")
    auto_collect.set_defaults(
        handler=lambda store, args: _use(store, CollectExperiment).execute(args.attempt_id)
    )
    auto_reconcile = auto_actions.add_parser(
        "reconcile", help="UNKNOWNのコンテナ停止状態を照合（再実行なし）"
    )
    auto_reconcile.add_argument("attempt_id")
    auto_reconcile.set_defaults(
        handler=lambda store, args: _use(store, ReconcileExperiment).execute(args.attempt_id)
    )

    daily_parser = commands.add_parser("daily", help="Dailyを保存・任意でNotionとSlackへ同期")
    daily_parser.add_argument("--brief", type=Path, help="考察・次の作業・限界のJSON")
    daily_parser.add_argument("--publish", action="store_true")
    daily_parser.set_defaults(
        handler=lambda store, args: _use(store, BuildDaily).execute(
            args.brief, publish=args.publish
        ),
        exit_code=_operation_exit_code,
    )


def _operation_exit_code(result, sync_of=lambda result: result.get("sync")):
    """未完了は2、ローカルは完了したが外部同期が未完了なら3。"""
    if not isinstance(result, dict):
        return 0
    if result.get("status") in UNFINISHED or result.get("local_outcome") in UNFINISHED_LOCAL:
        return 2
    synchronization = sync_of(result)
    if isinstance(synchronization, dict) and synchronization.get("status") not in {
        "DONE",
        "LOCAL_ONLY",
    }:
        return 3
    return 0


def _nightly_sync(result):
    # 夜間ジョブの同期状態は、報告に含まれるDailyの同期結果で判定する。
    synchronization = result.get("sync")
    night_result = result.get("result")
    if isinstance(night_result, dict):
        daily_result = night_result.get("daily")
        if isinstance(daily_result, dict):
            synchronization = daily_result.get("sync")
    return synchronization


def _nightly_exit_code(result):
    return _operation_exit_code(result, _nightly_sync)


# --- 夜間ジョブ ------------------------------------------------------------


def _add_nightly(commands):
    nightly = commands.add_parser("nightly", help="夜間ジョブの登録・ローカル実行・報告")
    nightly.set_defaults(exit_code=_nightly_exit_code)
    night_actions = nightly.add_subparsers(dest="nightly_action", required=True)
    for action, usecase in (("register", RegisterNightlyJob), ("revise", ReviseNightlyJob)):
        sub = night_actions.add_parser(action)
        sub.add_argument("spec_file", type=Path)
        sub.set_defaults(
            handler=lambda store, args, usecase=usecase: (
                _use(store, usecase).execute(args.spec_file).to_dict()
            )
        )
    night_actions.add_parser("list").set_defaults(
        handler=lambda store, args: [
            job.to_dict() for job in _use(store, INightlyJobQueryRepository).find_all()
        ]
    )
    night_actions.add_parser("recover").set_defaults(
        handler=lambda store, args: [
            job.to_dict() for job in _use(store, RecoverNightlyJobs).execute()
        ]
    )
    job_handlers = {
        "show": lambda store, args: (
            _use(store, INightlyJobQueryRepository).find_by_id(args.job_id).to_dict()
        ),
        "cancel": lambda store, args: _use(store, CancelNightlyJob).execute(args.job_id).to_dict(),
        "resolve": lambda store, args: (
            _use(store, ResolveNightlyJob).execute(args.job_id, args.note).to_dict()
        ),
        "run": lambda store, args: _use(store, RunNightlyJob).execute(
            args.job_id,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
        ),
        "report": lambda store, args: _use(store, ReportNightlyJob).execute(
            args.job_id, publish=args.publish, refresh=args.refresh
        ),
        "cloud-run": lambda store, args: _use(store, RunCloudJob).execute(
            args.job_id,
            args.config,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
            publish=args.publish_daily,
        ),
        "cloud-resolve": lambda store, args: _use(store, ResolveCloudJob).execute(
            args.job_id, args.config, args.note
        ),
    }
    for action, handler in job_handlers.items():
        sub = night_actions.add_parser(action)
        sub.add_argument("job_id")
        sub.set_defaults(handler=handler)
        if action in {"resolve", "cloud-resolve"}:
            if action == "cloud-resolve":
                sub.add_argument("--config", type=Path, required=True)
            sub.add_argument("--note", required=True)
        if action in {"run", "cloud-run"}:
            if action == "cloud-run":
                sub.add_argument("--config", type=Path, required=True)
            sub.add_argument("--codex", default="codex", help="信頼するCodex実行ファイル")
            sub.add_argument("--subscription-only-confirmed", action="store_true")
            sub.add_argument("--run-experiments", action="store_true")
            if action == "cloud-run":
                sub.add_argument(
                    "--publish-daily", action="store_true", help="完了受領後にDailyを公開"
                )
        if action == "report":
            sub.add_argument("--publish", action="store_true")
            sub.add_argument(
                "--refresh", action="store_true", help="保存済みDailyを残して現在の台帳から再生成"
            )
    task_ref = night_actions.add_parser(
        "task-reference", help="Git内Taskから本文なしの受付JSONを生成"
    )
    task_ref.add_argument("--config", type=Path, required=True)
    task_ref.add_argument("--project-id", required=True)
    task_ref.add_argument("--task-id", required=True)
    task_ref.add_argument("--job-id", required=True)
    task_ref.add_argument("--not-before", required=True)
    task_ref.add_argument("--deadline", required=True)
    task_ref.add_argument("--weekly", action="store_true")
    task_ref.add_argument("--output", type=Path, required=True)
    task_ref.set_defaults(handler=task_reference)
    for operation in ("register", "revise", "cancel", "show"):
        sub = night_actions.add_parser("cloud-" + operation, help="受付APIの" + operation)
        sub.add_argument("--config", type=Path, required=True)
        if operation in {"register", "revise"}:
            sub.add_argument("reference_file", type=Path)
        else:
            sub.add_argument("job_id")
        sub.set_defaults(
            handler=lambda store, args, operation=operation: _use(store, ManageCloudJob).execute(
                operation,
                args.config,
                reference_path=getattr(args, "reference_file", None),
                job_id=getattr(args, "job_id", None),
            )
        )
    enq = night_actions.add_parser(
        "enqueue", help="朝のレビュー後、今夜のTaskをorigin/mainの最新commitで登録"
    )
    enq.add_argument("task_id")
    enq.add_argument("--config", type=Path, required=True)
    enq.add_argument("--project-id", help="接続設定のprojectsのキー。登録が1件だけなら省略可")
    enq.add_argument("--ref", default="origin/main", help="採用するGit参照")
    enq.add_argument("--commit", help="完全なcommit SHA。指定時は--refを使わない")
    enq.add_argument("--no-fetch", action="store_true", help="git fetch originを省略")
    enq.add_argument("--start", default="01:00", help="開始時刻（JST, HH:MM）")
    enq.add_argument("--deadline", default="06:00", help="期限（JST, HH:MM）")
    enq.add_argument("--weekly", action="store_true")
    enq.add_argument("--dry-run", action="store_true", help="送信・設定更新をせず内容だけ表示")
    enq.set_defaults(
        handler=lambda store, args: _use(store, EnqueueCloudJob).execute(
            args.config,
            args.project_id,
            args.task_id,
            ref=args.ref,
            commit=args.commit,
            start=args.start,
            deadline=args.deadline,
            weekly=args.weekly,
            fetch=not args.no_fetch,
            dry_run=args.dry_run,
        )
    )
    poll = night_actions.add_parser("cloud-poll", help="当日の実行可能ジョブを最大1件取得")
    poll.set_defaults(
        handler=lambda store, args: _use(store, PollCloudJobs).execute(
            args.config,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
            publish=args.publish_daily,
        )
    )
    launch = night_actions.add_parser("launchd-write", help="launchd設定の生成（登録はしない）")
    launch.set_defaults(
        handler=lambda store, args: nightly_launchd.launchd_write(
            store,
            args.config,
            args.token_file,
            args.output,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
            publish=args.publish_daily,
        )
    )
    for sub in (poll, launch):
        sub.add_argument("--config", type=Path, required=True)
        sub.add_argument("--codex", default="codex")
        sub.add_argument("--subscription-only-confirmed", action="store_true")
        sub.add_argument("--run-experiments", action="store_true")
        sub.add_argument("--publish-daily", action="store_true", help="完了受領後にDailyを公開")
    launch.add_argument("--token-file", type=Path, required=True)
    launch.add_argument("--output", type=Path, required=True)


def morning_preview(store, args):
    jobs = [
        j
        for j in (job.to_dict() for job in _use(store, INightlyJobQueryRepository).find_all())
        if j["project_id"] == args.project_id and j["scheduled_date"] == args.day
    ]
    return {"text": morning_text(args.day, jobs[-1] if jobs else None)}


def task_reference(store, args):
    value = task_repository.build(
        cloudflare_client.configuration(args.config),
        args.project_id,
        args.task_id,
        args.job_id,
        args.not_before,
        args.deadline,
        weekly=args.weekly,
    )
    if args.output.exists():
        raise ResearchError("既存の出力は上書きしません")
    atomic_write(args.output, json.dumps(value, ensure_ascii=False, indent=2).encode())
    return {"status": "PREPARED", "job_id": args.job_id, "reference": str(args.output)}
