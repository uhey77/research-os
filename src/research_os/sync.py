"""Prepare connected Notion delivery and gate Slack on its matching receipt."""

from uuid import UUID

from .notion_export import export_notion
from .outbox import Outbox
from .slack import send_one
from .validation import ResearchError


def prepare(store, notion_destination, data_source_id, slack_destination):
    """Idempotent local preparation; Notion writes are performed by the connector."""
    latest = {}
    for record in store.records():
        if record["summary"].get("kind") != "dclg-unit-comparison":
            continue
        spec = record["spec"]
        key = (spec["project_id"], spec["experiment_id"])
        if key not in latest or latest[key]["spec"]["revision"] < spec["revision"]:
            latest[key] = record
    result = []
    ledger = Outbox(store)
    for (project, experiment), record in sorted(latest.items()):
        store.verify(record)
        exported = export_notion(store, project, experiment, notion_destination, data_source_id)
        item = next(e for e in ledger.list() if e["event_id"] == exported["event_id"])
        action = "NOTION_DELIVERY_REQUIRED"
        slack_id = None
        if item["status"] == "SUCCEEDED":
            if not item["external_id"]:
                raise ResearchError("Notionの保存確認済みページIDがありません")
            slack = ledger.enqueue(project, experiment, slack_destination)
            if slack["snapshot_hash"] != item["snapshot_hash"]:
                raise ResearchError("同期準備中に結果が変更されました。再準備してください")
            slack_id = slack["event_id"]
            action = "DONE" if slack["status"] == "SUCCEEDED" else "SLACK_DELIVERY_REQUIRED"
            if slack["status"] not in {"PENDING", "SUCCEEDED"}:
                action = "NEEDS_RECONCILIATION"
        elif item["status"] != "PENDING":
            action = "NEEDS_RECONCILIATION"
        result.append(
            {
                "project_id": project,
                "experiment_id": experiment,
                "revision": record["spec"]["revision"],
                "action": action,
                "notion_event_id": item["event_id"],
                "slack_event_id": slack_id,
                "notion_page_id": item["external_id"],
                "notion_export": exported if action == "NOTION_DELIVERY_REQUIRED" else None,
            }
        )
    return result


def notify(store, slack_event_id, notion_destination):
    """Send exactly the requested event only after the same snapshot reached Notion."""
    events = Outbox(store).list()
    slack = next((e for e in events if e["event_id"] == slack_event_id), None)
    if not slack or not slack["destination"].startswith("slack:"):
        raise ResearchError("Slackの配送イベントがありません")
    notion = next(
        (
            e
            for e in events
            if e["destination"] == notion_destination
            and e["project_id"] == slack["project_id"]
            and e["experiment_id"] == slack["experiment_id"]
            and e["revision"] == slack["revision"]
            and e["snapshot_hash"] == slack["snapshot_hash"]
            and e["status"] == "SUCCEEDED"
        ),
        None,
    )
    if not notion or not notion_destination.startswith("notion:"):
        raise ResearchError("同じ結果のNotion保存が未確認のため通知しません")
    try:
        page_id = UUID(notion["external_id"]).hex
    except (ValueError, TypeError, AttributeError) as exc:
        raise ResearchError("NotionページIDが不正です") from exc
    return send_one(
        store,
        slack["destination"],
        event_id=slack_event_id,
        notion_url="https://www.notion.so/" + page_id,
    )


def configure_immediate(store, notion_destination, data_source_id, slack_destination):
    import json

    from .notion_http import client_for
    from .slack import _secret_path
    from .store import atomic_write
    from .validation import canonical

    source = str(UUID(data_source_id))
    client_for(store).call("GET", f"data_sources/{source}")
    if not _secret_path(store, slack_destination).exists():
        raise ResearchError("SlackのWebhookを先に設定してください")
    with store.connection() as db:
        binding = db.execute(
            "SELECT config_json FROM destination_bindings WHERE destination=?",
            (notion_destination,),
        ).fetchone()
    if not binding or json.loads(binding[0]) != {"service": "notion", "data_source_id": source}:
        raise ResearchError("Notionの登録済み送信先と一致しません")
    config = {
        "notion_destination": notion_destination,
        "data_source_id": source,
        "slack_destination": slack_destination,
    }
    atomic_write(store.root / "immediate-sync.json", canonical(config).encode())
    return {"enabled": True, **config}


def after_import(store, record):
    import json

    from .notion_http import deliver

    path = store.root / "immediate-sync.json"
    if not path.exists():
        return {"status": "NOT_CONFIGURED"}
    if record["summary"].get("kind") != "dclg-unit-comparison":
        return {"status": "UNSUPPORTED_FORMAT"}
    config = json.loads(path.read_text())
    spec = record["spec"]
    result = deliver(
        store,
        spec["project_id"],
        spec["experiment_id"],
        config["notion_destination"],
        config["data_source_id"],
    )
    if result["status"] != "SUCCEEDED":
        return {"status": "NOTION_PENDING", "delivery_status": result["status"]}
    slack = Outbox(store).enqueue(
        spec["project_id"], spec["experiment_id"], config["slack_destination"]
    )
    if slack["snapshot_hash"] != record["snapshot_hash"]:
        raise ResearchError("同期中に新しい版が登録されました。最新結果で再度同期してください")
    if slack["status"] == "SUCCEEDED":
        return {"status": "DONE"}
    sent = notify(store, slack["event_id"], config["notion_destination"])
    return {
        "status": "DONE" if sent.get("status") == "SUCCEEDED" else "SLACK_PENDING",
        "slack": sent,
    }
