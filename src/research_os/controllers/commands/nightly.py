"""夜間ジョブの登録・実行・報告と受付APIの操作。"""

import json
from pathlib import Path

from research_os.controllers.commands.common import operation_exit_code, use
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.git import task_repository
from research_os.infrastructures.launchd import nightly_launchd
from research_os.usecase.nightly.cancel_nightly_job import CancelNightlyJob
from research_os.usecase.nightly.cloud_bridge import ResolveCloudJob, RunCloudJob
from research_os.usecase.nightly.cloud_poll import PollCloudJobs
from research_os.usecase.nightly.codex_runner import ReportNightlyJob, RunNightlyJob
from research_os.usecase.nightly.intake import EnqueueCloudJob, ManageCloudJob
from research_os.usecase.nightly.recover_nightly_jobs import RecoverNightlyJobs
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob
from research_os.usecase.nightly.resolve_nightly_job import ResolveNightlyJob
from research_os.usecase.nightly.revise_nightly_job import ReviseNightlyJob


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
    return operation_exit_code(result, _nightly_sync)


def add_nightly(commands):
    nightly = commands.add_parser("nightly", help="夜間ジョブの登録・ローカル実行・報告")
    nightly.set_defaults(exit_code=_nightly_exit_code)
    night_actions = nightly.add_subparsers(dest="nightly_action", required=True)
    for action, usecase in (("register", RegisterNightlyJob), ("revise", ReviseNightlyJob)):
        sub = night_actions.add_parser(action)
        sub.add_argument("spec_file", type=Path)
        sub.set_defaults(
            handler=lambda store, args, usecase=usecase: (
                use(store, usecase).execute(args.spec_file).to_dict()
            )
        )
    night_actions.add_parser("list").set_defaults(
        handler=lambda store, args: [
            job.to_dict() for job in use(store, INightlyJobQueryRepository).find_all()
        ]
    )
    night_actions.add_parser("recover").set_defaults(
        handler=lambda store, args: [
            job.to_dict() for job in use(store, RecoverNightlyJobs).execute()
        ]
    )
    job_handlers = {
        "show": lambda store, args: (
            use(store, INightlyJobQueryRepository).find_by_id(args.job_id).to_dict()
        ),
        "cancel": lambda store, args: use(store, CancelNightlyJob).execute(args.job_id).to_dict(),
        "resolve": lambda store, args: (
            use(store, ResolveNightlyJob).execute(args.job_id, args.note).to_dict()
        ),
        "run": lambda store, args: use(store, RunNightlyJob).execute(
            args.job_id,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
        ),
        "report": lambda store, args: use(store, ReportNightlyJob).execute(
            args.job_id, publish=args.publish, refresh=args.refresh
        ),
        "cloud-run": lambda store, args: use(store, RunCloudJob).execute(
            args.job_id,
            args.config,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
            publish=args.publish_daily,
        ),
        "cloud-resolve": lambda store, args: use(store, ResolveCloudJob).execute(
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
            handler=lambda store, args, operation=operation: use(store, ManageCloudJob).execute(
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
        handler=lambda store, args: use(store, EnqueueCloudJob).execute(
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
        handler=lambda store, args: use(store, PollCloudJobs).execute(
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
