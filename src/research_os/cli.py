"""Research records and explicitly invoked outbound delivery."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import autonomy, cloud_bridge, codex_runner, daily, intake, nightly_service, task_refs
from .backup import create_backup, restore_backup
from .discovery import discover_dclg
from .experiments import Proposals
from .nightly_jobs import NightlyJobs
from .notion_export import export_notion
from .notion_http import configure as configure_notion
from .outbox import Outbox
from .reports import render_context
from .slack import configure, send_one
from .store import Store, atomic_write, now
from .sync import after_import, configure_immediate, notify, prepare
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
    outbox = commands.add_parser("outbox", help="ローカルの送信待ち・配送状態を管理（通信なし）")
    actions = outbox.add_subparsers(dest="outbox_action", required=True)
    enqueue = actions.add_parser("enqueue", help="指定実験の最新版を送信待ちとして登録")
    enqueue.add_argument("project_id")
    enqueue.add_argument("experiment_id")
    enqueue.add_argument("--destination", required=True, help="例: notion:research-home")
    actions.add_parser("list", help="送信内容・配送履歴を確認")
    actions.add_parser("recover", help="期限切れの配送試行をUNKNOWNにする")
    retry = actions.add_parser("retry", help="未配送が確認されたFAILEDを再試行待ちにする")
    retry.add_argument("event_id")
    resolve = actions.add_parser("resolve", help="旧送信処理を停止し、外部で照合した結果を記録")
    resolve.add_argument("event_id")
    resolve.add_argument("--outcome", choices=["SUCCEEDED", "FAILED"], required=True)
    resolve.add_argument(
        "--note", required=True, help="送信処理の停止確認と照合の根拠。秘密情報禁止"
    )
    resolve.add_argument("--external-id", help="配送成功を確認したページ・メッセージID")
    notion = commands.add_parser("notion", help="Notion向け送信データの準備と認証設定")
    notion_actions = notion.add_subparsers(dest="notion_action", required=True)
    exporter = notion_actions.add_parser("export")
    exporter.add_argument("project_id")
    exporter.add_argument("experiment_id")
    exporter.add_argument("--destination", required=True)
    exporter.add_argument("--data-source-id", required=True)
    credentials = notion_actions.add_parser("configure", help="Notion認証を非表示入力で保存")
    credentials.add_argument("--data-source-id", required=True)
    slack = commands.add_parser("slack", help="Slack Webhookを設定・明示送信")
    slack_actions = slack.add_subparsers(dest="slack_action", required=True)
    setup = slack_actions.add_parser("configure", help="Webhookを非表示入力で保存")
    setup.add_argument("--destination", required=True)
    setup.add_argument("--team-id", required=True)
    setup.add_argument("--channel-id", required=True)
    sender = slack_actions.add_parser("send", help="送信待ちを最大1件投稿（通信あり）")
    sender.add_argument("--destination", required=True)
    sync = commands.add_parser("sync", help="Notion保存とSlack通知を連携")
    sync_actions = sync.add_subparsers(dest="sync_action", required=True)
    plan = sync_actions.add_parser("prepare", help="未同期結果を準備（通信なし）")
    plan.add_argument("--notion-destination", required=True)
    plan.add_argument("--data-source-id", required=True)
    plan.add_argument("--slack-destination", required=True)
    notification = sync_actions.add_parser("notify", help="Notion保存確認済みの結果を通知")
    notification.add_argument("event_id")
    notification.add_argument("--notion-destination", required=True)
    immediate = sync_actions.add_parser("enable-immediate", help="対応形式の登録直後同期を有効化")
    immediate.add_argument("--notion-destination", required=True)
    immediate.add_argument("--data-source-id", required=True)
    immediate.add_argument("--slack-destination", required=True)
    retry_sync = sync_actions.add_parser("run", help="既存結果の同期を再開（UNKNOWNは再送しない）")
    retry_sync.add_argument("project_id")
    retry_sync.add_argument("experiment_id")
    sync_actions.add_parser("disable-immediate", help="登録直後の同期を停止")
    experiment = commands.add_parser(
        "experiment", help="固定した実行候補を保存・検査（実験は起動しない）"
    )
    exp_actions = experiment.add_subparsers(dest="experiment_action", required=True)
    registration = exp_actions.add_parser("register")
    registration.add_argument("spec_file", type=Path)
    exp_actions.add_parser("list")
    preflight = exp_actions.add_parser("check")
    preflight.add_argument("project_id")
    preflight.add_argument("experiment_id")
    preflight.add_argument("--revision", type=int, required=True)
    autonomous = commands.add_parser("autonomy", help="隔離した実験の実行・自動収集")
    auto_actions = autonomous.add_subparsers(dest="autonomy_action", required=True)
    auto_setup = auto_actions.add_parser("configure", help="明示した範囲の自動実験を有効にする")
    auto_setup.add_argument("--repository", required=True, type=Path)
    auto_setup.add_argument("--project-id", required=True)
    auto_setup.add_argument("--image", required=True, help="ローカルDockerイメージのsha256 ID")
    auto_setup.add_argument("--daily-seconds", required=True, type=int)
    auto_setup.add_argument("--cpus", type=int, default=2)
    auto_setup.add_argument("--memory", default="2g")
    auto_actions.add_parser("status")
    auto_actions.add_parser("disable", help="今後の自動実験起動を無効化（実行中は別途停止）")
    auto_run = auto_actions.add_parser("run", help="固定仕様を実行して結果を自動収集・同期")
    auto_run.add_argument("spec_file", type=Path)
    auto_collect = auto_actions.add_parser("collect", help="正常終了した実験の収集・同期を再開")
    auto_collect.add_argument("attempt_id")
    auto_reconcile = auto_actions.add_parser(
        "reconcile", help="UNKNOWNのコンテナ停止状態を照合（再実行なし）"
    )
    auto_reconcile.add_argument("attempt_id")
    daily_parser = commands.add_parser("daily", help="Dailyを保存・任意でNotionとSlackへ同期")
    daily_parser.add_argument("--brief", type=Path, help="考察・次の作業・限界のJSON")
    daily_parser.add_argument("--publish", action="store_true")
    nightly = commands.add_parser("nightly", help="夜間ジョブの登録・ローカル実行・報告")
    night_actions = nightly.add_subparsers(dest="nightly_action", required=True)
    for action in ("register", "revise"):
        night_actions.add_parser(action).add_argument("spec_file", type=Path)
    night_actions.add_parser("list")
    night_actions.add_parser("recover")
    for action in ("show", "cancel", "resolve", "run", "report", "cloud-run", "cloud-resolve"):
        sub = night_actions.add_parser(action)
        sub.add_argument("job_id")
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
    for operation in ("register", "revise", "cancel", "show"):
        sub = night_actions.add_parser("cloud-" + operation, help="受付APIの" + operation)
        sub.add_argument("--config", type=Path, required=True)
        if operation in {"register", "revise"}:
            sub.add_argument("reference_file", type=Path)
        else:
            sub.add_argument("job_id")
    enq = night_actions.add_parser(
        "enqueue", help="朝のレビュー後、今夜のTaskをorigin/mainの最新commitで登録"
    )
    enq.add_argument("task_id")
    enq.add_argument("--config", type=Path, required=True)
    enq.add_argument("--project-id", default="multilingual-embedding-geometry")
    enq.add_argument("--ref", default="origin/main", help="採用するGit参照")
    enq.add_argument("--commit", help="完全なcommit SHA。指定時は--refを使わない")
    enq.add_argument("--no-fetch", action="store_true", help="git fetch originを省略")
    enq.add_argument("--start", default="01:00", help="開始時刻（JST, HH:MM）")
    enq.add_argument("--deadline", default="06:00", help="期限（JST, HH:MM）")
    enq.add_argument("--weekly", action="store_true")
    enq.add_argument("--dry-run", action="store_true", help="送信・設定更新をせず内容だけ表示")
    poll = night_actions.add_parser("cloud-poll", help="当日の実行可能ジョブを最大1件取得")
    launch = night_actions.add_parser("launchd-write", help="launchd設定の生成（登録はしない）")
    for sub in (poll, launch):
        sub.add_argument("--config", type=Path, required=True)
        sub.add_argument("--codex", default="codex")
        sub.add_argument("--subscription-only-confirmed", action="store_true")
        sub.add_argument("--run-experiments", action="store_true")
        sub.add_argument("--publish-daily", action="store_true", help="完了受領後にDailyを公開")
    launch.add_argument("--token-file", type=Path, required=True)
    launch.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    store = Store(args.state_dir)
    try:
        if args.command == "nightly":
            jobs = NightlyJobs(store)
            action = args.nightly_action
            if action == "task-reference":
                value = task_refs.build(
                    cloud_bridge.configuration(args.config),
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
                result = {
                    "status": "PREPARED",
                    "job_id": args.job_id,
                    "reference": str(args.output),
                }
            elif action in {"cloud-register", "cloud-revise", "cloud-cancel", "cloud-show"}:
                result = intake.manage(
                    action.removeprefix("cloud-"),
                    args.config,
                    reference_path=getattr(args, "reference_file", None),
                    job_id=getattr(args, "job_id", None),
                )
            elif action == "enqueue":
                result = intake.enqueue(
                    store,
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
            elif action == "cloud-poll":
                result = nightly_service.poll(
                    store,
                    args.config,
                    executable=args.codex,
                    subscription_only_confirmed=args.subscription_only_confirmed,
                    run_experiments=args.run_experiments,
                    publish=args.publish_daily,
                )
            elif action == "launchd-write":
                result = nightly_service.launchd_write(
                    store,
                    args.config,
                    args.token_file,
                    args.output,
                    executable=args.codex,
                    subscription_only_confirmed=args.subscription_only_confirmed,
                    run_experiments=args.run_experiments,
                    publish=args.publish_daily,
                )
            elif action in {"register", "revise"}:
                result = getattr(jobs, action)(args.spec_file)
            elif action in {"list", "recover"}:
                result = getattr(jobs, action)()
            elif action == "show":
                result = jobs.get(args.job_id)
            elif action == "cancel":
                result = jobs.cancel(args.job_id)
            elif action == "resolve":
                result = jobs.resolve(args.job_id, args.note)
            elif action == "cloud-resolve":
                result = cloud_bridge.resolve(store, args.job_id, args.config, args.note)
            elif action == "cloud-run":
                result = cloud_bridge.run(
                    store,
                    args.job_id,
                    args.config,
                    executable=args.codex,
                    subscription_only_confirmed=args.subscription_only_confirmed,
                    run_experiments=args.run_experiments,
                    publish=args.publish_daily,
                )
            elif action == "run":
                result = codex_runner.run(
                    store,
                    args.job_id,
                    executable=args.codex,
                    subscription_only_confirmed=args.subscription_only_confirmed,
                    run_experiments=args.run_experiments,
                )
            else:
                result = codex_runner.report(
                    store, args.job_id, publish=args.publish, refresh=args.refresh
                )
        elif args.command == "daily":
            result = daily.build(store, args.brief, publish=args.publish)
        elif args.command == "autonomy":
            if args.autonomy_action == "configure":
                result = autonomy.configure(
                    store,
                    args.repository,
                    args.project_id,
                    args.image,
                    args.daily_seconds,
                    args.cpus,
                    args.memory,
                )
            elif args.autonomy_action == "disable":
                (store.root / "autonomy.json").unlink(missing_ok=True)
                result = {"enabled": False}
            elif args.autonomy_action == "status":
                result = autonomy.status(store)
            elif args.autonomy_action == "reconcile":
                result = autonomy.reconcile(store, args.attempt_id)
            elif args.autonomy_action == "collect":
                result = autonomy.collect(store, args.attempt_id)
            else:
                result = autonomy.execute(store, args.spec_file)
        elif args.command == "experiment":
            proposals = Proposals(store)
            if args.experiment_action == "register":
                result = proposals.register(args.spec_file)
            elif args.experiment_action == "list":
                result = proposals.list()
            else:
                result = proposals.check(args.project_id, args.experiment_id, args.revision)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 3 if not result["executable"] else 0
        elif args.command == "discover-dclg":
            result = discover_dclg(args.repository)
        elif args.command == "doctor":
            result = {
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
        elif args.command == "sync":
            if args.sync_action == "disable-immediate":
                (store.root / "immediate-sync.json").unlink(missing_ok=True)
                result = {"enabled": False}
            elif args.sync_action == "enable-immediate":
                result = configure_immediate(
                    store, args.notion_destination, args.data_source_id, args.slack_destination
                )
            elif args.sync_action == "run":
                records = [
                    r
                    for r in store.records()
                    if r["spec"]["project_id"] == args.project_id
                    and r["spec"]["experiment_id"] == args.experiment_id
                ]
                if not records:
                    raise ResearchError("取り込み済みの実験がありません")
                result = after_import(store, max(records, key=lambda r: r["spec"]["revision"]))
            elif args.sync_action == "prepare":
                result = prepare(
                    store, args.notion_destination, args.data_source_id, args.slack_destination
                )
            else:
                result = notify(store, args.event_id, args.notion_destination)
        elif args.command == "slack":
            if args.slack_action == "configure":
                result = configure(store, args.destination, args.team_id, args.channel_id)
            else:
                result = send_one(store, args.destination)
        elif args.command == "notion":
            if args.notion_action == "configure":
                result = configure_notion(store, args.data_source_id)
            else:
                result = export_notion(
                    store,
                    args.project_id,
                    args.experiment_id,
                    args.destination,
                    args.data_source_id,
                )
        elif args.command == "outbox":
            ledger = Outbox(store)
            if args.outbox_action == "enqueue":
                result = ledger.enqueue(args.project_id, args.experiment_id, args.destination)
            elif args.outbox_action == "list":
                result = ledger.list()
            elif args.outbox_action == "retry":
                result = ledger.retry(args.event_id)
            elif args.outbox_action == "resolve":
                result = ledger.resolve(args.event_id, args.outcome, args.note, args.external_id)
            else:
                result = ledger.recover()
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
            try:
                result["sync"] = after_import(store, record)
            except ResearchError, OSError, ValueError, KeyError:
                result["sync"] = {
                    "status": "PENDING",
                    "note": "ローカル保存済み。同期設定・配送台帳を確認してください",
                }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if result["sync"]["status"] not in {"DONE", "NOT_CONFIGURED", "UNSUPPORTED_FORMAT"}:
                return 3
            return 0 if record["summary"]["validation_status"] == "VALID" else 2
        else:
            records = store.records()
            if args.command == "status":
                deliveries = Outbox(store).list()
                result = [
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
                            == (
                                r["spec"]["project_id"],
                                r["spec"]["experiment_id"],
                                r["spec"]["revision"],
                            )
                        ],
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
                    atomic_write(
                        path, render_context(records, now(), Outbox(store).list()).encode()
                    )
                    result = {"context": str(path)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command in {"autonomy", "daily", "nightly"} and isinstance(result, dict):
            if result.get("status") in {
                "FAILED",
                "CANCELLED",
                "UNKNOWN",
                "HELD",
                "FINISH_PENDING",
                "BLOCKED",
            }:
                return 2
            if result.get("local_outcome") in {"FAILED", "CANCELLED", "UNKNOWN", "HELD"}:
                return 2
            synchronization = result.get("sync")
            if args.command == "nightly":
                night_result = result.get("result")
                if isinstance(night_result, dict):
                    daily_result = night_result.get("daily")
                    if isinstance(daily_result, dict):
                        synchronization = daily_result.get("sync")
            if isinstance(synchronization, dict) and synchronization.get("status") not in {
                "DONE",
                "LOCAL_ONLY",
            }:
                return 3
        return 0
    except (ResearchError, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
