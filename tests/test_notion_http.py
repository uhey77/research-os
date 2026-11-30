import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import test_dcld_unit_comparison
import test_notion_export
from ledgers import Outbox
from research_os.controllers.cli import main
from research_os.controllers.container import build_container
from research_os.infrastructures.git.vcs import GitReader
from research_os.infrastructures.notion.notion_http import (
    Client,
    NotionFailure,
    report_blocks,
)
from research_os.research.multilingual_embedding_geometry.dcld_unit_comparison import (
    load_dcld_unit_comparison,
)
from research_os.usecase.daily import daily
from research_os.usecase.delivery.deliver_to_notion import DeliverToNotion
from research_os.usecase.delivery.sync import NotifySlack, SyncAfterImport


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
        # 自動レポートの先頭段落だけを壊す。
        if self.corrupt and rows and rows[0]["type"] == "paragraph":
            rows[0]["paragraph"]["rich_text"] = []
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
            rows = self.blocks.setdefault(block_id, [])
            if data.get("position") == {"type": "start"}:
                rows[:0] = added
            else:
                rows.extend(added)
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
        return (
            build_container(self.store)
            .get(DeliverToNotion)
            .execute(
                "dclg",
                "DCLG-2026-09-20-UNIT-COMPARISON",
                "notion:test",
                self.source,
                self.research,
                self.client,
                attachment=attachment,
            )
        )

    def report(self, page_id):
        """区切り線より上の自動レポート部分。"""
        top = self.client.blocks[page_id]
        return top[: [b["type"] for b in top].index("divider")]

    def note(self, text):
        return {
            "id": str(uuid4()),
            "type": "paragraph",
            "paragraph": {"rich_text": [{"text": {"content": text}}]},
        }

    def test_create_verified_and_repeat_is_noop(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        props = self.client.page["properties"]
        self.assertEqual(set(props), {"Title", "Explanation", "Research", "日付"})
        self.assertEqual(props["Explanation"]["select"]["name"], "実験")
        self.assertEqual(props["Research"]["relation"], [{"id": self.research}])
        report = json.dumps(self.report(self.client.page["id"]), ensure_ascii=False)
        self.assertIn("元データのハッシュ：" + self.record["snapshot_hash"], report)
        self.assertNotIn("配送イベントID", report)
        count = len(self.client.writes)
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(len(self.client.writes), count)

    def test_new_revision_replaces_report_and_keeps_personal_edits(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        page = self.client.page
        pid = page["id"]
        note = self.note("本人の考察")
        self.client.blocks[pid].append(note)
        page["properties"]["Title"] = {"title": [{"text": {"content": "本人のタイトル"}}]}
        page["properties"]["Explanation"] = {"select": {"name": "参考"}}
        self.store.save_import(*load_dcld_unit_comparison(self.repo, revision=2, git=GitReader()))
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        self.assertEqual(len(self.client.pages), 1)
        self.assertEqual(self.client.blocks[pid][-1], note)
        types = [b["type"] for b in self.client.blocks[pid]]
        self.assertEqual(types.count("divider"), 1)
        self.assertEqual(types[types.index("divider") :], ["divider", "paragraph"])
        latest = self.store.latest("dclg", "DCLG-2026-09-20-UNIT-COMPARISON")
        report = json.dumps(self.report(pid), ensure_ascii=False)
        self.assertIn(latest["snapshot_hash"], report)
        self.assertNotIn(self.record["snapshot_hash"], report)
        self.assertEqual(
            page["properties"]["Title"]["title"][0]["text"]["content"], "本人のタイトル"
        )
        self.assertEqual(page["properties"]["Explanation"]["select"]["name"], "参考")

    def test_new_page_layout(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        top = self.client.blocks[self.client.page["id"]]
        # 見出し・トグルなしで自動レポートを置き、区切り線より下を本人の欄として空けておく。
        self.assertEqual(top[-1]["type"], "divider")
        self.assertEqual([b["type"] for b in top].count("divider"), 1)
        self.assertNotIn("toggle", [b["type"] for b in top])
        # タイトルと重なる先頭の見出しは載せない。
        self.assertNotIn("heading_1", [b["type"] for b in top])

    def test_block_added_above_divider_is_never_deleted(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        pid = self.client.page["id"]
        note = self.note("レポートの間に書いたメモ")
        self.client.blocks[pid].insert(1, note)
        self.store.save_import(*load_dcld_unit_comparison(self.repo, revision=2, git=GitReader()))
        self.assertEqual(self.send()["status"], "UNKNOWN")
        self.assertIn(note, self.client.blocks[pid])
        self.assertFalse(any(method == "DELETE" for method, _, _ in self.client.writes))

    def test_daily_blocks_have_no_title_heading_or_hash(self):
        build_container(self.store).get(daily.BuildDaily).execute(day="2026-09-27")
        record = self.store.latest(daily.DAILY_PROJECT, "DAILY-2026-09-27")
        blocks = report_blocks(record, attachment={"type": "embed", "embed": {}})
        self.assertEqual(blocks[0]["type"], "embed")
        text = json.dumps(blocks, ensure_ascii=False)
        self.assertNotIn("heading_1", text)
        self.assertNotIn(record["snapshot_hash"], text)
        self.assertNotIn("ローカル台帳", text)
        self.assertNotIn("AIによる", text)

    def test_missing_report_section_stops_in_unknown(self):
        self.assertEqual(self.send()["status"], "SUCCEEDED")
        pid = self.client.page["id"]
        self.client.blocks[pid] = [b for b in self.client.blocks[pid] if b["type"] != "divider"]
        self.store.save_import(*load_dcld_unit_comparison(self.repo, revision=2, git=GitReader()))
        self.assertEqual(self.send()["status"], "UNKNOWN")

    def test_html_report_is_attached_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            html = Path(tmp) / "job.html"
            html.write_text("<html>report</html>")
            self.assertEqual(self.send(attachment=html)["status"], "SUCCEEDED")
        self.assertEqual(self.client.uploads, [("job.html", "text/html", b"<html>report</html>")])
        # ファイル添付ではなく埋め込み（HTMLブロック）にして、ページ内で表示できるようにする。
        embeds = [b for b in self.report(self.client.page["id"]) if b["type"] == "embed"]
        self.assertEqual(len(embeds), 1)
        self.assertIn("file_upload", embeds[0]["embed"])
        self.assertEqual(self.report(self.client.page["id"])[0], embeds[0])

    def test_failed_upload_still_saves_report_with_note(self):
        self.client.fail_upload = True
        with tempfile.TemporaryDirectory() as tmp:
            html = Path(tmp) / "job.html"
            html.write_text("<html>report</html>")
            self.assertEqual(self.send(attachment=html)["status"], "SUCCEEDED")
        report = json.dumps(self.report(self.client.page["id"]), ensure_ascii=False)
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
        with patch.object(DeliverToNotion, "execute") as send:
            self.assertEqual(
                build_container(self.store).get(SyncAfterImport).execute(self.record)["status"],
                "NOT_CONFIGURED",
            )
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
            patch.object(DeliverToNotion, "execute", return_value={"status": "UNKNOWN"}),
            patch.object(NotifySlack, "execute") as notify,
        ):
            self.assertEqual(
                build_container(self.store).get(SyncAfterImport).execute(self.record)["status"],
                "NOTION_PENDING",
            )
            notify.assert_not_called()
        self.assertEqual(Outbox(self.store).list(), [])

    def test_import_cli_invokes_sync_after_local_commit(self):
        def check(record):
            self.assertTrue(
                any(r["snapshot_hash"] == record["snapshot_hash"] for r in fixture.store.records())
            )
            return {"status": "NOTION_PENDING"}

        # An unchanged import still provides an explicit opportunity to finish pending delivery.
        fixture = test_dcld_unit_comparison.DcldUnitComparisonTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with (
            patch.object(SyncAfterImport, "execute", side_effect=check),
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
        with patch("urllib.request.OpenerDirector.open", side_effect=OSError("ntn_testsecret")):
            with self.assertRaises(NotionFailure) as error:
                Client("ntn_testsecret").call("GET", "users/me")
        self.assertNotIn("ntn_testsecret", str(error.exception))
