"""実験の実行候補・自動実験・Daily。"""

from pathlib import Path

from research_os.controllers.commands.common import disable, operation_exit_code, use
from research_os.domain.models.experiment.repository import IProposalQueryRepository
from research_os.usecase.daily.daily import BuildDaily
from research_os.usecase.experiments.autonomy import (
    AutonomyStatus,
    CollectExperiment,
    ConfigureAutonomy,
    ExecuteExperiment,
    ReconcileExperiment,
)
from research_os.usecase.experiments.check_proposal import CheckProposal
from research_os.usecase.experiments.register_proposal import RegisterProposal


def add_execution(commands):
    experiment = commands.add_parser(
        "experiment", help="固定した実行候補を保存・検査（実験は起動しない）"
    )
    exp_actions = experiment.add_subparsers(dest="experiment_action", required=True)
    registration = exp_actions.add_parser("register")
    registration.add_argument("spec_file", type=Path)
    registration.set_defaults(
        handler=lambda store, args: use(store, RegisterProposal).execute(args.spec_file)
    )
    exp_actions.add_parser("list").set_defaults(
        handler=lambda store, args: [
            p.to_dict() for p in use(store, IProposalQueryRepository).find_all()
        ]
    )
    preflight = exp_actions.add_parser("check")
    preflight.add_argument("project_id")
    preflight.add_argument("experiment_id")
    preflight.add_argument("--revision", type=int, required=True)
    preflight.set_defaults(
        handler=lambda store, args: use(store, CheckProposal).execute(
            args.project_id, args.experiment_id, args.revision
        ),
        exit_code=lambda result: 0 if result["executable"] else 3,
    )

    autonomous = commands.add_parser("autonomy", help="隔離した実験の実行・自動収集")
    autonomous.set_defaults(exit_code=operation_exit_code)
    auto_actions = autonomous.add_subparsers(dest="autonomy_action", required=True)
    auto_setup = auto_actions.add_parser("configure", help="明示した範囲の自動実験を有効にする")
    auto_setup.add_argument("--repository", required=True, type=Path)
    auto_setup.add_argument("--project-id", required=True)
    auto_setup.add_argument("--image", required=True, help="ローカルDockerイメージのsha256 ID")
    auto_setup.add_argument("--daily-seconds", required=True, type=int)
    auto_setup.add_argument("--cpus", type=int, default=2)
    auto_setup.add_argument("--memory", default="2g")
    auto_setup.set_defaults(
        handler=lambda store, args: use(store, ConfigureAutonomy).execute(
            args.repository,
            args.project_id,
            args.image,
            args.daily_seconds,
            args.cpus,
            args.memory,
        )
    )
    auto_actions.add_parser("status").set_defaults(
        handler=lambda store, args: use(store, AutonomyStatus).execute()
    )
    auto_actions.add_parser(
        "disable", help="今後の自動実験起動を無効化（実行中は別途停止）"
    ).set_defaults(handler=lambda store, args: disable(store, "autonomy.json"))
    auto_run = auto_actions.add_parser("run", help="固定仕様を実行して結果を自動収集・同期")
    auto_run.add_argument("spec_file", type=Path)
    auto_run.set_defaults(
        handler=lambda store, args: use(store, ExecuteExperiment).execute(args.spec_file)
    )
    auto_collect = auto_actions.add_parser("collect", help="正常終了した実験の収集・同期を再開")
    auto_collect.add_argument("attempt_id")
    auto_collect.set_defaults(
        handler=lambda store, args: use(store, CollectExperiment).execute(args.attempt_id)
    )
    auto_reconcile = auto_actions.add_parser(
        "reconcile", help="UNKNOWNのコンテナ停止状態を照合（再実行なし）"
    )
    auto_reconcile.add_argument("attempt_id")
    auto_reconcile.set_defaults(
        handler=lambda store, args: use(store, ReconcileExperiment).execute(args.attempt_id)
    )

    daily_parser = commands.add_parser("daily", help="Dailyを保存・任意でNotionとSlackへ同期")
    daily_parser.add_argument("--brief", type=Path, help="考察・次の作業・限界のJSON")
    daily_parser.add_argument("--publish", action="store_true")
    daily_parser.set_defaults(
        handler=lambda store, args: use(store, BuildDaily).execute(
            args.brief, publish=args.publish
        ),
        exit_code=operation_exit_code,
    )
