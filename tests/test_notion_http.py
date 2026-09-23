import copy
import json
import unittest
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import test_notion_export
from research_os.notion_http import NotionFailure, deliver, report_blocks
from research_os.outbox import Outbox
from research_os.sync import after_import


class FakeNotion:
    def __init__(self, source):
        self.source = source
        self.page: Any = None
        self.blocks = {}
        self.writes = []
        self.fail_append = False
        self.corrupt = False

    def children(self, block_id):
        rows = copy.deepcopy(self.blocks.get(block_id, []))
        if self.corrupt and rows and rows[0]["type"] == "heading_1":
            rows[0]["heading_1"]["rich_text"] = []
        return rows

    def insert(self, children):
        result = []
        for b in copy.deepcopy(children):
            b["id"] = str(uuid4())
            nested = b[b["type"]].pop("children", [])
            self.blocks[b["id"]] = self.insert(nested)
            result.append(b)
        return result

    def call(self, method, path, data: Any = None):
        if path == f"data_sources/{self.source}":
            flat = {
                "Name": "title",
                "Project ID": "rich_text",
                "Experiment ID": "rich_text",
                "Revision": "number",
                "Record Type": "select",
                "Execution Status": "select",
                "Validation Status": "select",
                "Planned Runs": "number",
                "Completed Runs": "number",
                "Metric Name": "rich_text",
                "Unit": "rich_text",
                "Metric Value": "number",
                "Comparison Group": "rich_text",
                "Analysis Status": "select",
                "Review Status": "select",
                "Snapshot Hash": "rich_text",
                "Last Event ID": "rich_text",
            }
            return {"properties": {k: {"type": v} for k, v in flat.items()}}
        if path.endswith("/query"):
            return {"results": [copy.deepcopy(self.page)] if self.page else [], "has_more": False}
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(data)))
        if path == "pages":
            self.page = {
                "id": str(uuid4()),
                "parent": data["parent"],
                "properties": copy.deepcopy(data["properties"]),
            }
            self.blocks[self.page["id"]] = self.insert(data["children"])
            return copy.deepcopy(self.page)
        if path.startswith("blocks/"):
            if self.fail_append:
                raise NotionFailure("timeout")
            block_id = path.split("/")[1]
            added = self.insert(data["children"])
            self.blocks.setdefault(block_id, []).extend(added)
            return {"results": added}
        if path.startswith("pages/"):
            if method == "PATCH":
                self.page["properties"].update(copy.deepcopy(data["properties"]))
            return copy.deepcopy(self.page)
        raise AssertionError(path)


class NotionHttpTests(unittest.TestCase):
    def setUp(self):
        fixture = test_notion_export.NotionExportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store, self.record, self.source = fixture.store, fixture.record, fixture.source_id
        self.client = FakeNotion(self.source)

    def send(self):
        return deliver(
            self.store,
            "dclg",
            "DCLG-2026-09-20-UNIT-COMPARISON",
            "notion:test",
            self.source,
            self.client,
        )

    def test_create_verified_and_repeat_is_noop(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        count = len(self.client.writes)
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(len(self.client.writes), count)

    def test_existing_personal_notes_and_review_untouched(self):
        self.client.page = {
            "id": str(uuid4()),
            "parent": {"data_source_id": self.source},
            "properties": {
                "Revision": {"number": 0},
                "Review Status": {"select": {"name": "確認済み"}},
                "Name": {"title": [{"text": {"content": "本人のタイトル"}}]},
            },
        }
        pid = self.client.page["id"]
        self.client.blocks[pid] = [
            {
                "id": str(uuid4()),
                "type": "paragraph",
                "paragraph": {"rich_text": [{"text": {"content": "本人メモ"}}]},
            }
        ]
        original = copy.deepcopy(self.client.blocks[pid][0])
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(self.client.blocks[pid][0], original)
        self.assertEqual(
            self.client.page["properties"]["Review Status"]["select"]["name"], "確認済み"
        )
        self.assertEqual(
            self.client.page["properties"]["Name"]["title"][0]["text"]["content"], "本人のタイトル"
        )

    def test_partial_failure_stops_in_unknown(self):
        self.client.fail_append = True
        self.assertEqual(self.send()["status"], "UNKNOWN")
        count = len(self.client.writes)
        self.assertEqual(self.send()["status"], "BLOCKED")
        self.assertEqual(len(self.client.writes), count)

    def test_readback_mismatch_does_not_succeed(self):
        self.client.corrupt = True
        self.assertEqual(self.send()["status"], "UNKNOWN")

    def test_tables_and_no_local_paths(self):
        blocks = report_blocks(self.record, "event")
        self.assertTrue(any(b["type"] == "table" for b in blocks))
        self.assertNotIn("/Users/", json.dumps(blocks))
        self.assertNotIn(str(self.store.root), json.dumps(blocks))

    def test_disabled_hook_has_no_network(self):
        with patch("research_os.notion_http.deliver") as send:
            self.assertEqual(after_import(self.store, self.record)["status"], "NOT_CONFIGURED")
            send.assert_not_called()

    def test_failed_notion_never_notifies(self):
        config = {
            "notion_destination": "notion:test",
            "data_source_id": self.source,
            "slack_destination": "slack:test",
        }
        (self.store.root / "immediate-sync.json").write_text(json.dumps(config))
        with (
            patch("research_os.notion_http.deliver", return_value={"status": "UNKNOWN"}),
            patch("research_os.sync.notify") as notify,
        ):
            self.assertEqual(after_import(self.store, self.record)["status"], "NOTION_PENDING")
            notify.assert_not_called()
        self.assertEqual(Outbox(self.store).list(), [])

    def test_import_cli_invokes_sync_after_local_commit(self):
        import contextlib
        import io

        from research_os.cli import main

        def check(store, record):
            self.assertTrue(
                any(r["snapshot_hash"] == record["snapshot_hash"] for r in store.records())
            )
            return {"status": "NOTION_PENDING"}

        # An unchanged import still provides an explicit opportunity to finish pending delivery.
        import test_dcld_unit_comparison

        fixture = test_dcld_unit_comparison.DcldUnitComparisonTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with (
            patch("research_os.cli.after_import", side_effect=check),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = main(
                [
                    "--state-dir",
                    str(fixture.store.root),
                    "study",
                    "multilingual-embedding-geometry",
                    "import-dcld-unit-comparison",
                    str(fixture.repo),
                ]
            )
        self.assertEqual(code, 3)
        self.assertEqual(len(fixture.store.records()), 1)

    def test_token_not_exposed_on_transport_error(self):
        from research_os.notion_http import Client

        with patch("urllib.request.OpenerDirector.open", side_effect=OSError("ntn_testsecret")):
            with self.assertRaises(NotionFailure) as error:
                Client("ntn_testsecret").call("GET", "users/me")
        self.assertNotIn("ntn_testsecret", str(error.exception))
