import json
import tempfile
import unittest
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.research.multilingual_embedding_geometry.discovery import discover


class DiscoveryTests(unittest.TestCase):
    def test_reports_missing_and_mismatched_outputs_without_running_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src/dclg").mkdir(parents=True)
            (root / "src/dclg/__init__.py").write_text("raise RuntimeError('must not execute')")
            folder = root / "artifacts/massive_test/retrieval/labse"
            folder.mkdir(parents=True)
            manifest = {
                "model_key": "labse",
                "outputs": {"summary": "scores.csv", "missing": "missing.csv"},
                "row_counts": {"summary": 2},
            }
            (folder / "run_manifest.json").write_text(json.dumps(manifest))
            (folder / "scores.csv").write_text("metric,value\nrho,0.1\n")
            before = sorted(str(path) for path in root.rglob("*"))
            result = discover(root)
            candidate = result["candidates"][0]
            self.assertEqual(len(candidate["issues"]), 2)
            self.assertEqual(candidate["outputs"][0]["rows"], 1)
            self.assertIsNone(candidate["conditions"]["centroid_normalization"])
            self.assertEqual(before, sorted(str(path) for path in root.rglob("*")))

    def test_rejects_outside_evidence_and_continues_past_bad_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            (root / "src/dclg").mkdir(parents=True)
            folder = root / "artifacts/massive_test"
            folder.mkdir(parents=True)
            outside = Path(temporary) / "outside.csv"
            outside.write_text("secret\n1\n")
            (folder / "link.csv").symlink_to(outside)
            (folder / "a_manifest.json").write_text(json.dumps({"outputs": {"escape": "link.csv"}}))
            (folder / "b_manifest.json").write_text("broken")
            result = discover(root)
            self.assertEqual(len(result["candidates"]), 2)
            self.assertTrue(all(item["issues"] for item in result["candidates"]))
            self.assertNotIn("secret", json.dumps(result))

    def test_unknown_repository_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ResearchError):
                discover(temporary)
