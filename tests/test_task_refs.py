"""Task bodies are resolved from an approved immutable research repository commit."""

import contextlib
import io
import json
import unittest

import test_cloud_bridge
from research_os.controllers.cli import main
from research_os.domain.models import task_refs
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.git import task_repository


class TaskReferenceTests(unittest.TestCase):
    def setUp(self):
        self.base = test_cloud_bridge.BridgeTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.fixture = self.base.fixture
        self.config = cloudflare_client.configuration(self.base.config)
        self.ref = task_refs.reference(self.fixture.spec)
        self.path = self.fixture.repo / self.ref["task_path"]

    def commit(self):
        self.fixture.git("add", "research/tasks")
        self.fixture.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "Revise Task",
        )
        sha = self.fixture.git("rev-parse", "HEAD").strip()
        self.ref["code_commit"] = sha
        self.config = self.config.with_commit("synthetic", sha)

    def test_reference_contains_no_task_body_or_local_path(self):
        for key in task_refs.TEXT_FIELDS | {"repository"}:
            self.assertNotIn(key, self.ref)
            self.assertNotIn(self.fixture.spec[key], canonical(self.ref))
        self.assertEqual(self.ref["schema_version"], 2)
        self.assertEqual(task_repository.materialize(self.ref, self.config), self.fixture.spec)

    def test_uncommitted_changes_do_not_change_executed_task(self):
        body = json.loads(self.path.read_text())
        body["objective"] = "Uncommitted and must not execute"
        self.path.write_text(canonical(body))
        resolved = task_repository.materialize(self.ref, self.config)
        self.assertEqual(resolved["objective"], self.fixture.spec["objective"])
        self.assertIn("Uncommitted", self.path.read_text())

    def test_unapproved_commit_is_rejected(self):
        self.ref["code_commit"] = "0" * 40
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)

    def test_revision_mismatch_is_rejected(self):
        body = json.loads(self.path.read_text())
        body["task_revision"] = 2
        self.path.write_text(canonical(body))
        self.commit()
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)
        self.ref["task_revision"] = 2
        self.assertEqual(task_repository.materialize(self.ref, self.config)["task_revision"], 2)

    def test_other_project_task_is_rejected(self):
        body = json.loads(self.path.read_text())
        body["project_id"] = "other"
        self.path.write_text(canonical(body))
        self.commit()
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)

    def test_symlink_task_is_rejected_without_reading_target(self):
        self.path.unlink()
        self.path.symlink_to(self.fixture.root / "outside.json")
        self.commit()
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)

    def test_missing_committed_task_is_rejected(self):
        self.path.unlink()
        self.commit()
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)

    def test_reference_rejects_traversal_and_inline_text(self):
        for change in (
            {"task_path": "../secret.json"},
            {"objective": "private"},
            {"schema_version": 1},
        ):
            with self.assertRaises(ResearchError):
                task_refs.validate_reference({**self.ref, **change})

    def test_body_size_is_bounded(self):
        self.path.write_text(" " * (64 * 1024 + 1))
        self.commit()
        with self.assertRaises(ResearchError):
            task_repository.materialize(self.ref, self.config)

    def test_cli_exports_reference_without_network_or_execution(self):
        output = self.fixture.root / "reference.json"
        with contextlib.redirect_stdout(io.StringIO()):
            result = main(
                [
                    "--state-dir",
                    str(self.fixture.store.root),
                    "nightly",
                    "task-reference",
                    "--config",
                    str(self.base.config),
                    "--project-id",
                    "synthetic",
                    "--task-id",
                    self.ref["task_id"],
                    "--job-id",
                    "new-night",
                    "--not-before",
                    self.ref["not_before"],
                    "--deadline",
                    self.ref["deadline"],
                    "--output",
                    str(output),
                ]
            )
        self.assertEqual(result, 0)
        saved = json.loads(output.read_text())
        self.assertEqual(saved["job_id"], "new-night")
        self.assertFalse(task_refs.TEXT_FIELDS & saved.keys())
        self.assertEqual(self.base.client.calls, [])


if __name__ == "__main__":
    unittest.main()
