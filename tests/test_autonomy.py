import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_experiments
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.record_import import load_import
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.reports import render_report
from research_os.infrastructures.docker.docker_runner import DockerAdapter
from research_os.infrastructures.git.nightly_branch import git
from research_os.infrastructures.slack.slack import message
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.daily import daily
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.sync import SyncAfterImport
from research_os.usecase.experiments import autonomy
from research_os.usecase.experiments.runner import Coordinator

IMAGE = "sha256:" + "a" * 64


class FinishedProcess:
    """終了コード0で終わった実験プロセスの偽物。"""

    identity = {"fixture": True}

    def poll(self):
        return 0


class MetricsAdapter:
    """各条件に metrics.json を書いて、すぐ終わる隔離実行の偽物。"""

    def __init__(self, policy):
        self.policy = policy

    def authorize(self, *args):
        pass

    def spawn(self, spec, run, workspace):
        (workspace / "runtime-policy.json").write_text(canonical(self.policy))
        output = workspace / "output" / run["key"]
        output.mkdir()
        (output / "metrics.json").write_text('{"value": 2.5}')
        return FinishedProcess()


class LostStartAdapter:
    """コンテナの識別子を残したまま、起動の応答が失われる隔離実行の偽物。"""

    def authorize(self, *args):
        pass

    def spawn(self, spec, run, workspace):
        (workspace / (run["key"] + ".container.json")).write_text(
            canonical({"name": "research-os-" + "a" * 32})
        )
        raise OSError("start response lost")


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "state")

    def test_daily_idempotent_and_no_fake_experiment(self):
        first = build_container(self.store).get(daily.BuildDaily).execute(day="2026-09-22")
        second = build_container(self.store).get(daily.BuildDaily).execute(day="2026-09-22")
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        record = self.store.records()[0]
        self.assertEqual(record["record_type"], "DAILY")
        self.assertNotIn("平均：", render_report(record))
        exported = (
            build_container(self.store)
            .get(ExportToNotion)
            .execute(
                "research-daily",
                "DAILY-2026-09-22",
                "notion:test",
                "11111111-2222-4333-8444-555555555555",
                "66666666-2222-4333-8444-555555555555",
            )
        )
        props = exported["request"]["pages"][0]["properties"]
        self.assertEqual(props["Explanation"], "実験")
        self.assertEqual(props["date:日付:start"], "2026-09-22")
        self.assertFalse(
            build_container(self.store).get(daily.BuildDaily).execute(day="2026-09-22")["created"]
        )

    def test_analysis_change_keeps_previous_revision(self):
        build_container(self.store).get(daily.BuildDaily).execute(day="2026-09-22")
        brief = Path(self.tmp.name) / "brief.json"
        brief.write_text(
            json.dumps(
                {"findings": ["Observed"], "next_actions": ["Next"], "limitations": ["Limit"]}
            )
        )
        build_container(self.store).get(daily.BuildDaily).execute(brief, day="2026-09-22")
        self.assertEqual(sorted(r["spec"]["revision"] for r in self.store.records()), [1, 2])
        self.assertFalse(
            build_container(self.store)
            .get(daily.BuildDaily)
            .execute(brief, day="2026-09-22")["created"]
        )

    def test_publish_uses_receipt_gated_sync(self):
        with patch.object(SyncAfterImport, "execute", return_value={"status": "DONE"}) as sync:
            build_container(self.store).get(daily.BuildDaily).execute(publish=False)
            sync.assert_not_called()
            build_container(self.store).get(daily.BuildDaily).execute(publish=True)
            self.assertEqual(sync.call_count, 1)


class AutonomousTests(unittest.TestCase):
    def setUp(self):
        fixture = test_experiments.ProposalTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store, self.spec, self.root, self.repo = (
            fixture.store,
            fixture.spec,
            fixture.root,
            fixture.repo,
        )
        self.spec["limits"]["max_elapsed_seconds"] = 30
        self.spec["evaluation"]["aggregation"] = "mean"
        self.spec["output_directory"] = str(
            self.store.root
            / "results"
            / self.spec["project_id"]
            / self.spec["experiment_id"]
            / "rev-1"
        )
        self.spec["inputs"]["manifest"] = str(self.root / "empty.json")
        (self.root / "empty.json").write_text('{"files":[]}')
        self.spec["inputs"]["manifest_sha256"] = digest((self.root / "empty.json").read_bytes())
        self.path = self.root / "spec.json"
        self.policy = {
            "repository": str(self.repo),
            "project_id": self.spec["project_id"],
            "image": IMAGE,
            "daily_seconds": 60,
            "cpus": 1,
            "memory": "512m",
        }
        self.store.root.mkdir(exist_ok=True)
        (self.store.root / "autonomy.json").write_text(canonical(self.policy))
        self.write_spec()

    def write_spec(self):
        self.path.write_text(canonical(self.spec))

    def test_nightly_deadline_does_not_reserve_or_launch(self):
        with patch.object(Coordinator, "execute") as execute:
            with self.assertRaises(ResearchError):
                build_container(self.store).get(autonomy.ExecuteExperiment).execute(
                    self.path, job_deadline=time.time() + 5
                )
        execute.assert_not_called()
        self.assertEqual(
            build_container(self.store).get(autonomy.AutonomyStatus).execute()["reservations"], []
        )

    def test_nightly_cancel_before_reservation(self):
        with self.assertRaises(ResearchError):
            build_container(self.store).get(autonomy.ExecuteExperiment).execute(
                self.path, cancelled=lambda: True
            )
        self.assertEqual(
            build_container(self.store).get(autonomy.AutonomyStatus).execute()["reservations"], []
        )

    def test_nightly_origin_cannot_bypass_configured_repository(self):
        with self.assertRaises(ResearchError):
            build_container(self.store).get(autonomy.ExecuteExperiment).execute(
                self.path, workspace_origin=str(self.root / "other")
            )
        self.assertEqual(
            build_container(self.store).get(autonomy.AutonomyStatus).execute()["reservations"], []
        )

    def test_nightly_rejects_repository_other_than_configured(self):
        clone = self.root / "clone"
        git(self.repo, "clone", "--no-local", "--", str(self.repo), str(clone))
        self.spec["repository"] = str(clone)
        self.write_spec()
        with patch.object(Coordinator, "execute") as execute:
            with self.assertRaises(ResearchError):
                build_container(self.store).get(autonomy.ExecuteExperiment).execute(
                    self.path, workspace_origin=str(self.repo)
                )
        execute.assert_not_called()

    def test_nightly_in_research_repository_keeps_revocation(self):
        def run(coordinator, spec, *, cancelled):
            self.assertFalse(cancelled())
            (self.store.root / "autonomy.json").unlink()
            self.assertTrue(cancelled())
            return {"status": "CANCELLED"}

        with (
            patch("research_os.infrastructures.docker.docker_runner.image_id"),
            patch.object(Coordinator, "execute", autospec=True, side_effect=run),
        ):
            result = (
                build_container(self.store)
                .get(autonomy.ExecuteExperiment)
                .execute(self.path, workspace_origin=str(self.repo))
            )
        self.assertEqual(result["status"], "CANCELLED")

    def test_unconfigured_never_launches(self):
        (self.store.root / "autonomy.json").unlink()
        with self.assertRaises(ResearchError):
            build_container(self.store).get(autonomy.ExecuteExperiment).execute(self.path)

    def test_budget_and_duplicate_reservation_block_launch(self):
        with (
            patch("research_os.infrastructures.docker.docker_runner.image_id"),
            patch.object(Coordinator, "execute", return_value={"status": "FAILED"}) as execute,
        ):
            build_container(self.store).get(autonomy.ExecuteExperiment).execute(self.path)
            with self.assertRaises(ResearchError):
                build_container(self.store).get(autonomy.ExecuteExperiment).execute(self.path)
            self.spec["experiment_id"] = "another"
            self.spec["output_directory"] = str(
                self.store.root / "results" / self.spec["project_id"] / "another" / "rev-1"
            )
            self.spec["limits"]["max_elapsed_seconds"] = 40
            self.write_spec()
            with self.assertRaises(ResearchError):
                build_container(self.store).get(autonomy.ExecuteExperiment).execute(self.path)
            self.assertEqual(execute.call_count, 1)

    def test_failure_before_any_attempt_keeps_charge_without_blocking_forever(self):
        with (
            patch("research_os.infrastructures.docker.docker_runner.image_id"),
            patch.object(Coordinator, "execute", side_effect=OSError("crash")),
        ):
            with self.assertRaises(OSError):
                build_container(self.store).get(autonomy.ExecuteExperiment).execute(self.path)
        self.assertEqual(
            build_container(self.store)
            .get(autonomy.AutonomyStatus)
            .execute()["reservations"][0]["status"],
            "FAILED",
        )

    def test_collection_and_sync_without_reexecution(self):
        result = (
            build_container(self.store)
            .get(Coordinator)
            .with_adapter(MetricsAdapter(self.policy))
            .execute(self.spec)
        )
        with patch.object(SyncAfterImport, "execute", return_value={"status": "DONE"}):
            collected = (
                build_container(self.store)
                .get(autonomy.CollectExperiment)
                .execute(result["attempt_id"])
            )
            self.assertEqual(collected["status"], "COMPLETED")
            again = (
                build_container(self.store)
                .get(autonomy.CollectExperiment)
                .execute(result["attempt_id"])
            )
            self.assertEqual(again["status"], "COMPLETED")
        record = self.store.records()[0]
        self.assertEqual(record["record_type"], "AUTOMATED_EXECUTION")
        self.assertEqual(record["execution"]["image"], IMAGE)
        self.assertIn("自動実験", render_report(record))
        self.assertNotIn("実験は実行していません", render_report(record))
        self.store.verify(record)
        exported = (
            build_container(self.store)
            .get(ExportToNotion)
            .execute(
                self.spec["project_id"],
                self.spec["experiment_id"],
                "notion:test",
                "11111111-2222-4333-8444-555555555555",
                "66666666-2222-4333-8444-555555555555",
            )
        )
        page = exported["request"]["pages"][0]
        self.assertEqual(page["properties"]["Explanation"], "実験")
        self.assertIn("平均：2.5", page["content"])

    def test_reconcile_never_restarts_a_container(self):
        coordinator = build_container(self.store).get(Coordinator).with_adapter(LostStartAdapter())
        with self.assertRaises(OSError):
            coordinator.execute(self.spec)
        attempt = coordinator.list()[0]
        with patch(
            "research_os.infrastructures.docker.docker_runner.docker",
            return_value=canonical({"Status": "running", "Running": True}),
        ):
            with self.assertRaises(ResearchError):
                build_container(self.store).get(autonomy.ReconcileExperiment).execute(
                    attempt["attempt_id"]
                )
        self.assertEqual(coordinator.list()[0]["status"], "UNKNOWN")
        with patch(
            "research_os.infrastructures.docker.docker_runner.docker",
            return_value=canonical({"Status": "created", "Running": False, "ExitCode": 128}),
        ) as calls:
            result = (
                build_container(self.store)
                .get(autonomy.ReconcileExperiment)
                .execute(attempt["attempt_id"])
            )
            self.assertEqual(result["status"], "FAILED")
            self.assertTrue(all(c.args[0] == "inspect" for c in calls.call_args_list))

    def test_docker_mounts_and_network_are_restricted(self):
        workspace = self.root / "workspace"
        (workspace / "output").mkdir(parents=True)
        adapter = DockerAdapter(self.policy, "hash", 10**12)
        with patch(
            "research_os.infrastructures.docker.docker_runner.docker", return_value="id"
        ) as call:
            adapter.spawn(self.spec, self.spec["runs"][0], workspace)
        args = call.call_args_list[0].args
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertIn("--read-only", args)
        self.assertNotIn(str(self.store.root / "secrets"), " ".join(args))
        self.assertNotIn("docker.sock", " ".join(args))
        self.assertIn("/usr/bin/timeout", args)

    def test_slack_distinguishes_automatic_execution(self):
        result = message(
            {
                "payload": {
                    "record_type": "AUTOMATED_EXECUTION",
                    "summary": {"validation_status": "VALID"},
                },
                "experiment_id": "test",
                "revision": 1,
                "event_id": "test",
            }
        )
        self.assertIn("自動実験", result["text"])
        self.assertNotIn("再実行・AI分析は行っていません", result["text"])


class ConditionalAggregationTests(unittest.TestCase):
    def test_none_does_not_average_conditions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for source in Path("examples/historical").glob("*.json"):
                shutil.copyfile(source, root / source.name)
            manifest = json.loads((root / "import.json").read_text())
            manifest["evaluation"]["aggregation"] = "none"
            (root / "import.json").write_text(json.dumps(manifest))
            _, summary, _, _ = load_import(root / "import.json")
            self.assertEqual(summary["validation_status"], "VALID")
            self.assertIsNone(summary["value"])
