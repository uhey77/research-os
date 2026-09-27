import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import test_notion_export
from research_os.notion_http import NotionFailure, deliver, report_blocks
from research_os.outbox import Outbox
from research_os.studies.multilingual_embedding_geometry.dcld_unit_comparison import (
    load_dcld_unit_comparison,
)
from research_os.sync import after_import


class FakeNotion:
    def __init__(self, source):
        self.source = source
        self.pages: dict[str, Any] = {}
        self.blocks: dict[str, list] = {}
        self.writes = []
        self.uploads = []
        self.fail_append = False
        self.fail_upload = False
        self.corrupt = False

    @property
    def page(self):
        return next(iter(self.pages.values()), None)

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

    def upload(self, filename, content_type, data):
        if self.fail_upload:
            raise NotionFailure("upload failed")
        self.uploads.append((filename, content_type, data))
        return str(uuid4())

    def call(self, method, path, data: Any = None):
        if path == f"data_sources/{self.source}":
            flat = {
                "Title": "title",
                "Explanation": "select",
                "Research": "relation",
                "URL": "url",
                "日付": "date",
            }
            return {"properties": {k: {"type": v} for k, v in flat.items()}}
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(data)))
        if path == "pages":
            page = {
                "id": str(uuid4()),
                "parent": data["parent"],
                "properties": copy.deepcopy(data["properties"]),
            }
            self.pages[page["id"]] = page
            self.blocks[page["id"]] = self.insert(data["children"])
            return copy.deepcopy(page)
        if method == "DELETE":
            block_id = path.split("/")[1]
            for rows in self.blocks.values():
                rows[:] = [b for b in rows if b["id"] != block_id]
            return {}
        if path.startswith("blocks/"):
            if self.fail_append:
                raise NotionFailure("timeout")
            block_id = path.split("/")[1]
            added = self.insert(data["children"])
            self.blocks.setdefault(block_id, []).extend(added)
            return {"results": added}
        if path.startswith("pages/"):
            page = self.pages[path.split("/")[1]]
            if method == "PATCH":
                page["properties"].update(copy.deepcopy(data["properties"]))
            return copy.deepcopy(page)
        raise AssertionError(path)


class NotionHttpTests(unittest.TestCase):
    def setUp(self):
        fixture = test_notion_export.NotionExportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store, self.record, self.source = fixture.store, fixture.record, fixture.source_id
        self.research, self.repo = fixture.research_id, fixture.repo
        self.client = FakeNotion(self.source)

    def send(self, attachment=None):
        return deliver(
            self.store,
            "dclg",
            "DCLG-2026-09-20-UNIT-COMPARISON",
            "notion:test",
            self.source,
            self.research,
            self.client,
            attachment=attachment,
        )

    def toggle(self, page_id):
        toggles = [b for b in self.client.blocks[page_id] if b["type"] == "toggle"]
        self.assertEqual(len(toggles), 1)
        return self.client.blocks[toggles[0]["id"]]

    def test_create_verified_and_repeat_is_noop(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        props = self.client.page["properties"]
        self.assertEqual(set(props), {"Title", "Explanation", "Research", "日付"})
        self.assertEqual(props["Explanation"]["select"]["name"], "実験")
        self.assertEqual(props["Research"]["relation"], [{"id": self.research}])
        report = json.dumps(self.toggle(self.client.page["id"]), ensure_ascii=False)
        self.assertIn("元データのハッシュ：" + self.record["snapshot_hash"], report)
        self.assertNotIn("配送イベントID", report)
        count = len(self.client.writes)
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(len(self.client.writes), count)

    def test_new_revision_replaces_report_and_keeps_personal_edits(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        page = self.client.page
        pid = page["id"]
        note = {
            "id": str(uuid4()),
            "type": "paragraph",
            "paragraph": {"rich_text": [{"text": {"content": "本人の考察"}}]},
        }
        self.client.blocks[pid].append(note)
        page["properties"]["Title"] = {"title": [{"text": {"content": "本人のタイトル"}}]}
        page["properties"]["Explanation"] = {"select": {"name": "参考"}}
        self.store.save_import(*load_dcld_unit_comparison(self.repo, revision=2))
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(len(self.client.pages), 1)
        self.assertEqual(self.client.blocks[pid][-1], note)
        self.assertEqual(
            [b["type"] for b in self.client.blocks[pid]],
            ["toggle", "heading_2", "paragraph", "paragraph"],
        )
        latest = self.store.latest("dclg", "DCLG-2026-09-20-UNIT-COMPARISON")
        report = json.dumps(self.toggle(pid), ensure_ascii=False)
        self.assertIn(latest["snapshot_hash"], report)
        self.assertNotIn(self.record["snapshot_hash"], report)
        self.assertEqual(
            page["properties"]["Title"]["title"][0]["text"]["content"], "本人のタイトル"
        )
        self.assertEqual(page["properties"]["Explanation"]["select"]["name"], "参考")

    def test_missing_report_section_stops_in_unknown(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        pid = self.client.page["id"]
        self.client.blocks[pid] = [b for b in self.client.blocks[pid] if b["type"] != "toggle"]
        self.store.save_import(*load_dcld_unit_comparison(self.repo, revision=2))
        self.assertEqual(self.send()["status"], "UNKNOWN")

    def test_html_report_is_attached_inside_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            html = Path(tmp) / "job.html"
            html.write_text("<html>report</html>")
            self.assertEqual(self.send(attachment=html)["status"], "SUCCEEDED")
        self.assertEqual(self.client.uploads, [("job.html", "text/html", b"<html>report</html>")])
        files = [b for b in self.toggle(self.client.page["id"]) if b["type"] == "file"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["file"]["type"], "file_upload")

    def test_failed_upload_still_saves_report_with_note(self):
        self.client.fail_upload = True
        with tempfile.TemporaryDirectory() as tmp:
            html = Path(tmp) / "job.html"
            html.write_text("<html>report</html>")
            self.assertEqual(self.send(attachment=html)["status"], "SUCCEEDED")
        report = json.dumps(self.toggle(self.client.page["id"]), ensure_ascii=False)
        self.assertIn("添付できませんでした", report)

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
        blocks = report_blocks(self.record)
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
            "research_page_id": self.research,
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
