import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from research_os.controllers.cli import main
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.record_import import load_import
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.infrastructures.sqlite.store import Store


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.manifest = self.source / "import.json"
        self.evaluation = {
            "metric": "duration",
            "unit": "seconds",
            "evaluator_revision": "v1",
            "comparison_group": "same-input-cpu",
            "aggregation": "mean",
        }
        # Invalid values are deliberately injected by the rejection tests below.
        self.spec: dict[str, Any] = {
            "schema_version": 1,
            "project_id": "test",
            "experiment_id": "EXP-001",
            "revision": 1,
            "question": "合成データの取り込み検証",
            "evaluation": self.evaluation,
            "runs": [
                {"run_id": "RUN-001", "condition": "fixture-a", "metrics_file": "a.json"},
                {"run_id": "RUN-002", "condition": "fixture-b", "metrics_file": "b.json"},
            ],
        }
        self.write(self.manifest, self.spec)
        self.metric("a.json", value=2)
        self.metric("b.json", value=4)
        self.store = Store(self.root / "state")

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def metric(self, name, **changes):
        metric = {k: v for k, v in self.evaluation.items() if k != "aggregation"}
        metric.update(changes)
        self.write(self.source / name, metric)

    def test_import_preserves_evidence_and_has_no_approval(self):
        record, created = self.store.import_results(self.manifest)
        self.assertTrue(created)
        self.assertEqual(record["summary"]["value"], 3)
        self.assertIsNone(record["approval_reference"])
        self.assertEqual(record["record_type"], "HISTORICAL_IMPORT")
        saved = Path(record["artifact_path"])
        self.assertEqual(
            (saved / "runs/RUN-001/metrics.json").read_bytes(),
            (self.source / "a.json").read_bytes(),
        )
        self.assertIn("過去の結果として取り込み", (saved / "report.md").read_text())
        self.assertIn("未実施", (saved / "report.md").read_text())
        self.store.verify(record)

    def test_reimport_is_idempotent(self):
        first, _ = self.store.import_results(self.manifest)
        second, created = self.store.import_results(self.manifest)
        self.assertFalse(created)
        self.assertEqual(first, second)
        self.assertEqual(len(self.store.records()), 1)

    def test_changed_evidence_requires_new_revision(self):
        first, _ = self.store.import_results(self.manifest)
        self.metric("a.json", value=100)
        with self.assertRaises(ResearchError):
            self.store.import_results(self.manifest)
        self.assertEqual(self.store.records()[0], first)
        self.spec["revision"] = 2
        self.write(self.manifest, self.spec)
        self.store.import_results(self.manifest)
        self.assertEqual(len(self.store.records()), 2)

    def test_invalid_values_and_metadata_prevent_all_aggregation(self):
        for changes in (
            {"value": True},
            {"value": None},
            {"value": "2"},
            {"value": float("nan")},
            {"value": float("inf")},
            {"value": 2, "unit": "ms"},
            {"value": 2, "evaluator_revision": "other"},
            {"value": 2, "comparison_group": "different"},
            {"value": 2, "metric": "other"},
        ):
            with self.subTest(changes=changes):
                self.metric("a.json", **changes)
                _, summary, _, _ = load_import(self.manifest)
                self.assertEqual(summary["validation_status"], "INVALID")
                self.assertIsNone(summary["value"])
                self.assertEqual(summary["planned_runs"], 2)

    def test_missing_file_is_recorded_without_exclusion(self):
        (self.source / "a.json").unlink()
        record, _ = self.store.import_results(self.manifest)
        self.assertEqual(record["summary"]["valid_runs"], 1)
        self.assertIsNone(record["summary"]["value"])
        self.store.verify(record)

    def test_malformed_metrics_are_preserved(self):
        (self.source / "a.json").write_text('{"value":2,"value":3}')
        record, _ = self.store.import_results(self.manifest)
        self.assertEqual(record["summary"]["validation_status"], "INVALID")
        self.assertIn("重複", record["summary"]["runs"][0]["errors"][0])

    def test_path_escape_and_symlink_escape_are_rejected(self):
        self.write(self.root / "outside.json", {"private": True})
        (self.source / "link.json").symlink_to(self.root / "outside.json")
        for path in ("../outside.json", "link.json", str(self.root / "outside.json")):
            self.spec["runs"][0]["metrics_file"] = path
            self.write(self.manifest, self.spec)
            with self.assertRaises(ResearchError):
                self.store.import_results(self.manifest)

    def test_invalid_spec_has_no_database_side_effect(self):
        original = copy.deepcopy(self.spec)
        for field, value in (
            ("experiment_id", "../escape"),
            ("revision", True),
            ("question", "<未設定>"),
        ):
            self.spec = copy.deepcopy(original)
            self.spec[field] = value
            self.write(self.manifest, self.spec)
            with self.assertRaises(ResearchError):
                self.store.import_results(self.manifest)
            self.assertFalse(self.store.root.exists())

    def test_duplicate_run_rejected(self):
        self.spec["runs"][1]["run_id"] = "RUN-001"
        self.write(self.manifest, self.spec)
        with self.assertRaises(ResearchError):
            self.store.import_results(self.manifest)

    def test_tamper_blocks_reimport_and_context(self):
        record, _ = self.store.import_results(self.manifest)
        (Path(record["artifact_path"]) / "runs/RUN-001/metrics.json").write_text("{}")
        with self.assertRaises(ResearchError):
            self.store.import_results(self.manifest)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--state-dir", str(self.store.root), "context", "build"]), 1)
        self.assertFalse((self.store.root / "context/latest.md").exists())

    def test_orphan_bundle_is_reconciled_after_database_loss(self):
        record, _ = self.store.import_results(self.manifest)
        with self.store.connection() as db:
            db.execute("DELETE FROM historical_imports")
            db.commit()
        restored, _ = self.store.import_results(self.manifest)
        self.assertEqual(record, restored)
        self.assertEqual(len(self.store.records()), 1)

    def test_cli_invalid_result_is_nonzero_but_evidence_is_saved(self):
        self.metric("a.json", value=False)
        with contextlib.redirect_stdout(io.StringIO()):
            result = main(
                ["--state-dir", str(self.store.root), "import-results", str(self.manifest)]
            )
        self.assertEqual(result, 2)
        self.assertEqual(len(self.store.records()), 1)

    def test_context_and_doctor_make_no_execution_claims(self):
        self.store.import_results(self.manifest)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--state-dir", str(self.store.root), "doctor"]), 0)
        self.assertIn("autonomy status", json.loads(output.getvalue())["execution"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--state-dir", str(self.store.root), "context", "build"]), 0)
        context = (self.store.root / "context/latest.md").read_text()
        self.assertIn("未取得", context)
        self.assertIn("EXP-001", context)

    def test_backup_restores_matching_evidence_to_new_location(self):
        original, _ = self.store.import_results(self.manifest)
        backup = self.root / "backup"
        create_backup(self.store, backup)
        restored = Store(self.root / "restored")
        restore_backup(backup, restored.root)
        records = restored.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["summary"], original["summary"])
        self.assertTrue(Path(records[0]["artifact_path"]).is_relative_to(restored.root))
        restored.verify(records[0])
        self.assertFalse(restored.import_results(self.manifest)[1])

    def test_backup_corruption_does_not_create_destination(self):
        self.store.import_results(self.manifest)
        backup = self.root / "backup"
        create_backup(self.store, backup)
        (backup / "state.sqlite3").write_bytes(b"corrupted")
        with self.assertRaises(ResearchError):
            restore_backup(backup, self.root / "restored")
        self.assertFalse((self.root / "restored").exists())

    def test_restore_refuses_existing_state(self):
        self.store.import_results(self.manifest)
        backup = self.root / "backup"
        create_backup(self.store, backup)
        with self.assertRaises(ResearchError):
            restore_backup(backup, self.store.root)
        self.store.verify(self.store.records()[0])


if __name__ == "__main__":
    unittest.main()
