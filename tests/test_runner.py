import subprocess
import unittest

import test_experiments
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.clock import CallableClock
from research_os.infrastructures.files import AtomicFileWriter
from research_os.infrastructures.git.experiment_sources import git
from research_os.infrastructures.git.experiment_workspace import stage
from research_os.infrastructures.sqlite.experiment_repository import quarantine_restored_runs
from research_os.usecase.experiments.runner import Coordinator


class FakeProcess:
    identity = {"fixture": "no-real-process"}

    def __init__(self, code):
        self.code = code
        self.stopped = False

    def poll(self):
        return self.code

    def stop(self):
        self.stopped = True
        self.code = -15


class TestAdapter:
    def __init__(self, codes):
        self.codes = iter(codes)
        self.processes = []

    def authorize(self, fingerprint, spec):
        pass

    def spawn(self, spec, run, workspace):
        process = FakeProcess(next(self.codes))
        self.processes.append(process)
        return process


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_experiments.ProposalTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store, self.spec = self.fixture.store, self.fixture.spec

    def test_default_adapter_never_launches(self):
        runner = build_container(self.store).get(Coordinator)
        with self.assertRaises(ResearchError):
            runner.execute(self.spec)
        self.assertEqual(runner.list(), [])

    def test_stage_uses_committed_code_and_copies_input(self):
        (self.fixture.repo / "main.py").write_text("changed")
        destination = self.fixture.root / "staged"
        stage(self.spec, destination, AtomicFileWriter())
        self.assertEqual((destination / "code/main.py").read_text(), 'print("synthetic fixture")\n')
        self.fixture.data.write_text("changed input")
        self.assertEqual((destination / "inputs/000000").read_text(), "synthetic input")
        self.assertFalse((destination / "code").joinpath("notion.token").exists())

    def test_success_is_collecting_not_completed(self):
        runner = build_container(self.store).get(Coordinator).with_adapter(TestAdapter([0]))
        self.assertEqual(runner.execute(self.spec)["status"], "COLLECTING")
        with self.assertRaises(ResearchError):
            runner.execute(self.spec)

    def test_failure_does_not_start_remaining_conditions(self):
        self.spec["runs"].append({"key": "two", "parameters": {}, "seed": None})
        self.spec["limits"]["max_runs"] = 2
        adapter = TestAdapter([1, 0])
        self.assertEqual(
            build_container(self.store)
            .get(Coordinator)
            .with_adapter(adapter)
            .execute(self.spec)["status"],
            "FAILED",
        )
        self.assertEqual(len(adapter.processes), 1)

    def test_timeout_stops_live_handle(self):
        ticks = iter([0, 0, 6])
        adapter = TestAdapter([None])
        result = (
            build_container(self.store, clock=CallableClock(lambda: next(ticks)))
            .get(Coordinator)
            .with_adapter(adapter)
            .execute(self.spec)
        )
        self.assertEqual(result["status"], "CANCELLED")
        self.assertTrue(adapter.processes[0].stopped)

    def test_cancel_before_spawn(self):
        adapter = TestAdapter([0])
        result = (
            build_container(self.store)
            .get(Coordinator)
            .with_adapter(adapter)
            .execute(self.spec, cancelled=lambda: True)
        )
        self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(adapter.processes, [])

    def test_spawn_failure_becomes_unknown(self):
        adapter = TestAdapter([])
        runner = build_container(self.store).get(Coordinator).with_adapter(adapter)
        with self.assertRaises(StopIteration):
            runner.execute(self.spec)
        self.assertEqual(runner.list()[0]["status"], "UNKNOWN")
        with self.assertRaises(ResearchError):
            runner.execute(self.spec)

    def test_restore_quarantines_inflight(self):
        runner = build_container(self.store).get(Coordinator).with_adapter(TestAdapter([0]))
        runner.execute(self.spec)
        with self.store.connection() as db:
            db.execute("UPDATE execution_attempts SET status='RUNNING'")
            quarantine_restored_runs(db)
            db.commit()
        self.assertEqual(runner.list()[0]["status"], "UNKNOWN")


class StagingLinkTests(unittest.TestCase):
    def test_only_internal_links_are_allowed(self):
        fixture = test_experiments.ProposalTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        link = fixture.repo / "link.py"
        for destination, folder, allowed in [
            ("main.py", "internal", True),
            ("../outside", "external", False),
        ]:
            link.unlink(missing_ok=True)
            link.symlink_to(destination)
            subprocess.run(["git", "-C", str(fixture.repo), "add", "link.py"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(fixture.repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    folder,
                ],
                check=True,
            )
            fixture.spec["code_commit"] = git(fixture.repo, "rev-parse", "HEAD").decode().strip()
            if allowed:
                stage(fixture.spec, fixture.root / folder, AtomicFileWriter())
                self.assertEqual(
                    (fixture.root / folder / "code/link.py").read_text(),
                    'print("synthetic fixture")\n',
                )
            else:
                with self.assertRaises(ResearchError):
                    stage(fixture.spec, fixture.root / folder, AtomicFileWriter())
                self.assertFalse((fixture.root / folder).exists())
