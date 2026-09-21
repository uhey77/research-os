"""Explicit authorized live check. Creates a labeled synthetic Notion page and one notification."""

import json
import sys
from pathlib import Path

from research_os.dclg_import import load_dclg_comparison
from research_os.notion_http import block, client_for, deliver, scalar
from research_os.store import Store, atomic_write
from research_os.sync import after_import
from research_os.validation import canonical, digest

ROOT = Path(__file__).resolve().parents[1]


def run():
    sys.path.insert(0, str(ROOT / "tests"))
    import test_dclg_import

    main = Store(ROOT / ".research-os/state")
    store = Store(ROOT / ".research-os/live-sync-check")
    receipt = store.root / "result.json"
    if receipt.exists():
        print(receipt.read_text())
        raise SystemExit(0)
    store.root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with main.connection() as source, store.connection() as target:
        for row in source.execute("SELECT * FROM destination_bindings"):
            target.execute("INSERT OR IGNORE INTO destination_bindings VALUES (?,?)", tuple(row))
        target.commit()
    for name in ["notion.token", "slack-research.webhook"]:
        atomic_write(store.root / "secrets" / name, (main.root / "secrets" / name).read_bytes())
    atomic_write(
        store.root / "immediate-sync.json", (main.root / "immediate-sync.json").read_bytes()
    )
    fixture = test_dclg_import.DclgImportTests()
    fixture.setUp()
    try:

        def register(revision):
            spec, summary, blobs, _ = load_dclg_comparison(fixture.repo, revision)
            spec.update(
                project_id="research-os-selftest",
                experiment_id="SYNTHETIC-SYNC-20260921",
                question="【接続テスト・架空データ】実研究の結果ではありません。保存・メモ保持・通知の検証。",
            )
            blobs["import.json"] = (canonical(spec) + "\n").encode()
            snapshot = digest(
                canonical({name: digest(data) for name, data in blobs.items()}).encode()
            )
            return store._save_import(spec, summary, blobs, snapshot)[0]

        # Rev1 establishes a page before exercising an update with personal notes.
        one = next((r for r in store.records() if r["spec"]["revision"] == 1), None) or register(1)
        config = json.loads((store.root / "immediate-sync.json").read_text())
        delivered = deliver(
            store,
            one["spec"]["project_id"],
            one["spec"]["experiment_id"],
            config["notion_destination"],
            config["data_source_id"],
        )
        if delivered["status"] != "SUCCEEDED":
            print(canonical({"stage": "create", "status": delivered["status"]}))
            raise SystemExit(2)
        from research_os.outbox import Outbox

        event = next(e for e in Outbox(store).list() if e["revision"] == 1)
        pid = event["external_id"]
        c = client_for(store)
        note = "【接続テスト用の本人メモ】更新後にもこの文を保持する。実研究の判断ではありません。"
        if not any(
            b["type"] == "paragraph" and scalar({"rich_text": b["paragraph"]["rich_text"]}) == note
            for b in c.children(pid)
        ):
            c.call("PATCH", f"blocks/{pid}/children", {"children": [block("paragraph", note)]})
        c.call(
            "PATCH",
            f"pages/{pid}",
            {"properties": {"Review Status": {"select": {"name": "確認済み"}}}},
        )
        two = next((r for r in store.records() if r["spec"]["revision"] == 2), None) or register(2)
        outcome = after_import(store, two)
        if outcome["status"] != "DONE":
            print(canonical({"stage": "update_notify", **outcome}))
            raise SystemExit(3)
        again = after_import(store, two)
        page = c.call("GET", f"pages/{pid}")
        assert scalar(page["properties"]["Review Status"]) == "確認済み"
        assert scalar(page["properties"]["Revision"]) == 2
        assert any(
            b["type"] == "paragraph" and scalar({"rich_text": b["paragraph"]["rich_text"]}) == note
            for b in c.children(pid)
        )
        slack = [e for e in Outbox(store).list() if e["destination"] == "slack:research"]
        assert len(slack) == 1 and slack[0]["attempts"] == 1 and slack[0]["status"] == "SUCCEEDED"
        result = {
            "status": "DONE",
            "page_id": pid,
            "personal_note_preserved": True,
            "review_status_preserved": True,
            "repeat_result": again,
            "slack_attempts": 1,
            "slack_event_id": slack[0]["event_id"],
        }
        atomic_write(receipt, canonical(result).encode())
        print(canonical(result))
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    run()
