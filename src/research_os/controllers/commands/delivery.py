"""配送：outbox・Notion・Slack・同期。"""

from pathlib import Path

from research_os.controllers.commands.common import disable, use
from research_os.domain.models.delivery.repository import IDeliveryQueryService
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.infrastructures.launchd import daily_launchd
from research_os.infrastructures.notion.notion_http import configure as configure_notion
from research_os.infrastructures.slack import slack_api
from research_os.infrastructures.slack.slack import configure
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


def add_delivery(commands):
    outbox = commands.add_parser("outbox", help="ローカルの送信待ち・配送状態を管理（通信なし）")
    actions = outbox.add_subparsers(dest="outbox_action", required=True)
    enqueue = actions.add_parser("enqueue", help="指定実験の最新版を送信待ちとして登録")
    enqueue.add_argument("project_id")
    enqueue.add_argument("experiment_id")
    enqueue.add_argument("--destination", required=True, help="例: notion:research-home")
    enqueue.set_defaults(
        handler=lambda store, args: use(store, EnqueueDelivery).execute(
            args.project_id, args.experiment_id, args.destination
        )
    )
    actions.add_parser("list", help="送信内容・配送履歴を確認").set_defaults(
        handler=lambda store, args: use(store, IDeliveryQueryService).find_all()
    )
    actions.add_parser("recover", help="期限切れの配送試行をUNKNOWNにする").set_defaults(
        handler=lambda store, args: use(store, RecoverDeliveries).execute()
    )
    retry = actions.add_parser("retry", help="未配送が確認されたFAILEDを再試行待ちにする")
    retry.add_argument("event_id")
    retry.set_defaults(handler=lambda store, args: use(store, RetryDelivery).execute(args.event_id))
    resolve = actions.add_parser("resolve", help="旧送信処理を停止し、外部で照合した結果を記録")
    resolve.add_argument("event_id")
    resolve.add_argument("--outcome", choices=["SUCCEEDED", "FAILED"], required=True)
    resolve.add_argument(
        "--note", required=True, help="送信処理の停止確認と照合の根拠。秘密情報禁止"
    )
    resolve.add_argument("--external-id", help="配送成功を確認したページ・メッセージID")
    resolve.set_defaults(
        handler=lambda store, args: use(store, ResolveDelivery).execute(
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
        handler=lambda store, args: use(store, ExportToNotion).execute(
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
        handler=lambda store, args: use(store, SendToSlack).execute(args.destination)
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
        handler=lambda store, args: use(store, PrepareSync).execute(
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
        handler=lambda store, args: use(store, NotifySlack).execute(
            args.event_id, args.notion_destination
        )
    )
    immediate = sync_actions.add_parser("enable-immediate", help="対応形式の登録直後同期を有効化")
    immediate.add_argument("--notion-destination", required=True)
    immediate.add_argument("--data-source-id", required=True)
    immediate.add_argument("--research-page-id", required=True)
    immediate.add_argument("--slack-destination", required=True)
    immediate.set_defaults(
        handler=lambda store, args: use(store, ConfigureImmediateSync).execute(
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
        handler=lambda store, args: disable(store, "immediate-sync.json")
    )


def sync_latest(store, args):
    record = store.latest(args.project_id, args.experiment_id)
    if record is None:
        raise ResearchError("取り込み済みの実験がありません")
    return use(store, SyncAfterImport).execute(record)


def morning_preview(store, args):
    jobs = [
        j
        for j in (job.to_dict() for job in use(store, INightlyJobQueryRepository).find_all())
        if j["project_id"] == args.project_id and j["scheduled_date"] == args.day
    ]
    return {"text": morning_text(args.day, jobs[-1] if jobs else None)}
