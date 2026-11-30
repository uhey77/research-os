import contextlib
import io
import json
import unittest
from pathlib import Path

import test_dcld_unit_comparison
from ledgers import Outbox
from research_os.controllers.cli import main
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.git.vcs import GitReader
from research_os.research.multilingual_embedding_geometry.dcld_unit_comparison import (
    load_dcld_unit_comparison,
)
from research_os.usecase.delivery.export_to_notion import ExportToNotion


class NotionExportTests(unittest.TestCase):
    def setUp(self):
        fixture = test_dcld_unit_comparison.DcldUnitComparisonTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store = fixture.store
        self.repo = fixture.repo
        self.record, _ = self.store.save_import(
            *load_dcld_unit_comparison(fixture.repo, git=GitReader())
        )
        self.source_id = "11111111-2222-4333-8444-555555555555"
        self.research_id = "66666666-2222-4333-8444-555555555555"

    def export(self, source_id=None, research_id=None):
        return (
            build_container(self.store)
            .get(ExportToNotion)
            .execute(
                "dclg",
                "DCLG-2026-09-20-UNIT-COMPARISON",
                "notion:test",
                source_id or self.source_id,
                research_id or self.research_id,
            )
        )

    def test_export_is_repeatable_without_claiming_delivery(self):
        first = self.export()
        self.assertEqual(first, self.export())
        self.assertEqual(first["status"], "PENDING")
        self.assertEqual(Outbox(self.store).list()[0]["attempts"], 0)
        self.assertEqual(len(Outbox(self.store).list()), 1)

    def test_report_has_four_conditions_without_false_execution_claim(self):
        page = self.export()["request"]["pages"][0]
        properties = page["properties"]
        self.assertTrue(properties["Title"].startswith("DCLD尺度比較（2026-09-20）"))
        self.assertIn("研究全体の目的・次のTaskを限定するものではありません", page["content"])
        # 見える項目はTitle・Explanation・Research・日付だけ。照合用の値は本文に書く。
        self.assertEqual(
            set(properties),
            {"Title", "Explanation", "Research", "date:日付:start", "date:日付:is_datetime"},
        )
        self.assertEqual(properties["Explanation"], "実験")
        self.assertEqual(
            json.loads(properties["Research"]),
            ["https://www.notion.so/" + self.research_id.replace("-", "")],
        )
        self.assertRegex(properties["date:日付:start"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("元データのハッシュ：" + self.record["snapshot_hash"], page["content"])
        self.assertNotIn("配送イベントID", page["content"])
        self.assertIn('<table header-row="true">', page["content"])
        self.assertEqual(page["content"].count("\t<tr>"), 5)
        self.assertIn("検査済み条件：4/4", page["content"])
        self.assertTrue(page["content"].endswith("\n---\n"))
        self.assertNotIn("本人メモ", page["content"])
        for condition in self.record["summary"]["conditions"]:
            self.assertIn(f"{condition['metrics']['held_rho_median']:.6f}", page["content"])
        self.assertNotIn("/Users/", page["content"])
        self.assertNotIn("](sources/", page["content"])
        self.assertNotIn("recorded-code/", json.dumps(page["properties"]))

    def test_same_alias_cannot_be_retargeted(self):
        self.export()
        with self.assertRaises(ResearchError):
            self.export("22222222-2222-4333-8444-555555555555")
        with self.assertRaises(ResearchError):
            self.export(research_id="77777777-2222-4333-8444-555555555555")

    def test_invalid_source_id_has_no_delivery_side_effect(self):
        with self.assertRaises(ResearchError):
            self.export("not-a-uuid")
        self.assertEqual(Outbox(self.store).list(), [])

    def test_tampering_prevents_export(self):
        (Path(self.record["artifact_path"]) / "report.md").write_text("changed")
        with self.assertRaises(ResearchError):
            self.export()
        self.assertEqual(Outbox(self.store).list(), [])

    def test_existing_receipt_is_exposed_instead_of_requesting_a_new_page(self):
        self.export()
        ledger = Outbox(self.store)
        item = ledger.claim("notion:test")
        ledger.finish(item["event_id"], item["attempt_token"], "SUCCEEDED", external_id="page-1")
        output = self.export()
        self.assertEqual(output["existing_page_id"], "page-1")
        self.assertEqual(output["status"], "SUCCEEDED")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--state-dir", str(self.store.root), "context", "build"]), 0)
        context = (self.store.root / "context/latest.md").read_text()
        self.assertIn("notion:test / SUCCEEDED", context)
        self.assertIn("page-1", context)
        self.assertNotIn("外部同期：未実施", context)

    def test_cli_returns_a_local_export(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = main(
                [
                    "--state-dir",
                    str(self.store.root),
                    "notion",
                    "export",
                    "dclg",
                    "DCLG-2026-09-20-UNIT-COMPARISON",
                    "--destination",
                    "notion:test",
                    "--data-source-id",
                    self.source_id,
                    "--research-page-id",
                    self.research_id,
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.getvalue())["request"]["parent"]["data_source_id"], self.source_id
        )
