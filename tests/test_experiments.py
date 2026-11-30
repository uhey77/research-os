import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import digest
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.experiments.check_proposal import CheckProposal
from research_os.usecase.experiments.register_proposal import RegisterProposal


class ProposalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "deps.lock").write_text("synthetic dependency lock\n")
        (self.repo / "main.py").write_text('print("synthetic fixture")\n')
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        commit = (
            subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"])
            .decode()
            .strip()
        )
        self.data = self.root / "data.txt"
        self.data.write_text("synthetic input")
        self.manifest = self.root / "inputs.json"
        self.manifest.write_text(
            json.dumps(
                {"files": [{"path": str(self.data), "sha256": digest(self.data.read_bytes())}]}
            )
        )
        self.spec: dict[str, Any] = {
            "schema_version": 2,
            "project_id": "test",
            "experiment_id": "SYNTHETIC",
            "revision": 1,
            "question": "検証用の固定仕様。実研究ではない",
            "repository": str(self.repo),
            "code_commit": commit,
            "environment_lock_path": "deps.lock",
            "environment_lock_sha256": digest((self.repo / "deps.lock").read_bytes()),
            "entrypoint": {"argv": ["python", "main.py"]},
            "inputs": {
                "manifest": str(self.manifest),
                "manifest_sha256": digest(self.manifest.read_bytes()),
            },
            "evaluation": {
                "metric": "fixture",
                "unit": "count",
                "evaluator_revision": commit,
                "aggregation": "none",
            },
            "runs": [{"key": "one", "parameters": {}, "seed": None}],
            "runner_profile": "local-cpu",
            "limits": {
                "max_parallel_runs": 1,
                "max_runs": 1,
                "max_elapsed_seconds": 5,
                "paid_api_budget_jpy": 0,
            },
            "network": {"experiment_access": False, "allowed_destinations": []},
            "analysis": {"enabled": False, "max_calls": 0},
            "experiment_retries": 0,
            "output_directory": str(self.root / "output"),
        }
        self.path = self.root / "spec.json"
        self.store = Store(self.root / "state")
        self.container = build_container(self.store)

    def register(self):
        self.path.write_text(json.dumps(self.spec))
        return self.container.get(RegisterProposal).execute(self.path)

    def test_repeat_is_idempotent_and_never_approved(self):
        first = self.register()
        self.assertTrue(first["created"])
        self.assertFalse(self.register()["created"])
        result = self.container.get(CheckProposal).execute("test", "SYNTHETIC", 1)
        self.assertFalse(result["executable"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse((self.root / "output").exists())

    def test_changed_conditions_need_revision(self):
        old = self.register()["spec_hash"]
        self.spec["runs"][0]["seed"] = 12
        with self.assertRaises(ResearchError):
            self.register()
        self.spec["revision"] = 2
        self.assertNotEqual(self.register()["spec_hash"], old)

    def test_input_change_detected_at_check(self):
        self.register()
        self.data.write_text("changed")
        with self.assertRaises(ResearchError):
            self.container.get(CheckProposal).execute("test", "SYNTHETIC", 1)

    def test_worktree_changes_do_not_change_fixed_commit(self):
        self.register()
        (self.repo / "deps.lock").write_text("different working tree")
        self.assertTrue(
            self.container.get(CheckProposal).execute("test", "SYNTHETIC", 1)["checks"][
                "environment_lock_verified"
            ]
        )

    def test_wrong_lock_rejected(self):
        self.spec["environment_lock_sha256"] = "0" * 64
        with self.assertRaises(ResearchError):
            self.register()

    def test_fake_approval_rejected(self):
        self.spec["approved"] = True
        with self.assertRaises(ResearchError):
            self.register()

    def test_count_and_limits_validated(self):
        for field, value in [
            ("max_runs", 2),
            ("max_elapsed_seconds", None),
            ("max_parallel_runs", 2),
            ("paid_api_budget_jpy", 1),
        ]:
            with self.subTest(field=field):
                before = self.spec["limits"][field]
                self.spec["limits"][field] = value
                with self.assertRaises(ResearchError):
                    self.register()
                self.spec["limits"][field] = before

    def test_tampered_proposal_is_rejected(self):
        self.register()
        with self.store.connection() as db:
            db.execute("UPDATE experiment_proposals SET spec_hash=?", ("0" * 64,))
            db.commit()
        with self.assertRaises(ResearchError):
            self.container.get(CheckProposal).execute("test", "SYNTHETIC", 1)

    def test_backup_preserves_proposal_but_not_authority(self):
        self.register()
        backup = self.root / "backup"
        create_backup(self.store, backup)
        restored = self.root / "restored"
        restore_backup(backup, restored)
        result = build_container(Store(restored)).get(CheckProposal).execute("test", "SYNTHETIC", 1)
        self.assertFalse(result["executable"])
