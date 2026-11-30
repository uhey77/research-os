"""Durable bridge failure tests; actual synthetic Codex subprocess, no model calls."""

import json
import time
import unittest
from unittest.mock import patch

import test_nightly
from research_os.controllers.container import build_container
from research_os.domain.models import task_refs
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical
from research_os.infrastructures.cloudflare import bridge_journal, cloudflare_client
from research_os.infrastructures.git import vcs
from research_os.usecase.nightly import cloud_bridge, codex_runner
from research_os.usecase.nightly.nightly_jobs import NightlyJobs


def install_task(fixture):
    path = fixture.repo / task_refs.task_path(fixture.spec["task_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical({k: fixture.spec[k] for k in task_refs.BODY_FIELDS}))
    fixture.git("add", "research/tasks")
    fixture.git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "Add repository Task",
    )
    fixture.commit = fixture.git("rev-parse", "HEAD").strip()
    fixture.spec["code_commit"] = fixture.commit
    fixture.save_spec()


class Intake:
    def __init__(self, spec):
        self.spec = task_refs.reference(spec)
        self.state = "PENDING"
        self.calls = []
        self.drop = None
        self.receipt = None
        self.cancel = False

    def request(self, path, payload=None):
        action = path.split("/")[-1]
        self.calls.append(action)
        if action == "claim":
            assert self.state == "PENDING"
            self.state = "CLAIMED"
        if action == "start":
            assert self.state == "CLAIMED"
            self.state = "RUNNING"
        if action == "finish":
            assert payload is not None
            if self.receipt is not None:
                assert self.receipt == payload["report"]
            self.receipt = payload["report"]
            self.state = self.receipt["outcome"]
        if self.drop == action:
            raise ResearchError("synthetic response loss after write")
        return {
            "job": {
                "spec": self.spec,
                "status": self.state,
                "owner": "test-mac",
                "cancel_requested": self.cancel,
                "lease_until": (time.time() + 60) * 1000,
                "completion": self.receipt,
            },
            "attempt_token": "a" * 64,
            "execution_authorized": action == "start",
            "stop_requested": self.cancel,
            "recorded": action == "finish",
        }


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_nightly.NightlyTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        install_task(self.fixture)
        self.store = self.fixture.store
        self.job_id = self.fixture.spec["job_id"]
        self.client = Intake(self.fixture.spec)
        self.config = self.fixture.root / "bridge.json"
        self.config.write_text(
            canonical(
                {
                    "base_url": "http://127.0.0.1:8787",
                    "mac_id": "test-mac",
                    "projects": {
                        "synthetic": {
                            "repository": str(self.fixture.repo),
                            "code_commit": self.fixture.commit,
                        }
                    },
                }
            )
        )

    def run_bridge(self, mode="ok"):
        return (
            build_container(self.store)
            .get(cloud_bridge.RunCloudJob)
            .execute(
                self.job_id,
                self.config,
                executable=str(self.fixture.fake(mode)),
                subscription_only_confirmed=True,
                client=self.client,
            )
        )

    def test_actual_subprocess_to_daily_and_receipt_once(self):
        result = self.run_bridge()
        self.assertEqual(result["status"], "ACK")
        job = NightlyJobs(self.store).get(self.job_id)
        self.assertEqual(job["status"], "COMPLETED")
        self.assertIn("daily", job["result"])
        assert self.client.receipt is not None
        self.assertEqual(self.client.receipt["outcome"], "COMPLETED")
        self.assertEqual(self.run_bridge()["status"], "ACK")
        self.assertEqual(self.client.calls.count("start"), 1)
        self.assertNotIn("a" * 64, canonical(result))

    def test_publish_daily_after_receipt_and_failure_keeps_ack(self):
        calls = []

        def report(job_id, publish=False):
            calls.append((job_id, publish, self.client.receipt is not None))
            return {"result": {"daily": {"sync": {"status": "DONE"}}}}

        # 実Dailyを作成した後で、公開呼出しだけを差し替える
        original = codex_runner.ReportNightlyJob.execute

        def publish_only(usecase, job_id, *, publish=False, refresh=False):
            if publish:
                return report(job_id, publish)
            return original(usecase, job_id, publish=publish, refresh=refresh)

        with patch.object(codex_runner.ReportNightlyJob, "execute", publish_only):
            result = (
                build_container(self.store)
                .get(cloud_bridge.RunCloudJob)
                .execute(
                    self.job_id,
                    self.config,
                    executable=str(self.fixture.fake("ok")),
                    subscription_only_confirmed=True,
                    publish=True,
                    client=self.client,
                )
            )
        self.assertEqual(result["status"], "ACK")
        self.assertEqual(result["daily_sync"], {"status": "DONE"})
        self.assertEqual(calls, [(self.job_id, True, True)])

        def broken(usecase, job_id, *, publish=False, refresh=False):
            raise ResearchError("Notion不通")

        with patch.object(codex_runner.ReportNightlyJob, "execute", broken):
            again = (
                build_container(self.store).get(cloud_bridge.PublishNightlyDaily).execute(result)
            )
        self.assertEqual(again["status"], "ACK")
        self.assertEqual(again["daily_sync"]["status"], "ERROR")

    def test_lost_start_is_never_restarted(self):
        self.client.drop = "start"
        with patch.object(codex_runner.RunNightlyJob, "execute") as runner:
            self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
            self.client.drop = None
            self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
            runner.assert_not_called()
        self.assertEqual(self.client.calls.count("start"), 1)
        self.assertEqual(NightlyJobs(self.store).get(self.job_id)["status"], "UNKNOWN")

    def test_lost_claim_is_quarantined_without_start(self):
        self.client.drop = "claim"
        self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
        self.assertNotIn("start", self.client.calls)
        self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
        self.assertEqual(self.client.calls.count("claim"), 1)

    def test_finish_response_loss_replays_same_receipt_without_runner(self):
        self.client.drop = "finish"
        self.assertEqual(self.run_bridge()["status"], "FINISH_PENDING")
        assert self.client.receipt is not None
        receipt = dict(self.client.receipt)
        self.client.drop = None
        with patch.object(codex_runner.RunNightlyJob, "execute") as runner:
            self.assertEqual(self.run_bridge()["status"], "ACK")
            runner.assert_not_called()
        self.assertEqual(receipt, self.client.receipt)
        self.assertEqual(self.client.calls.count("start"), 1)

    def test_before_start_cancel_or_revision_mismatch_stops(self):
        original = self.client.request

        def request(path, payload=None):
            response = original(path, payload)
            if path.endswith("/claim"):
                response["job"]["cancel_requested"] = True
            return response

        with patch.object(self.client, "request", request):
            self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
        self.assertNotIn("start", self.client.calls)

    def test_bridge_record_prevents_direct_local_execution(self):
        jobs = NightlyJobs(self.store)
        jobs.register(self.fixture.spec_file)
        journal = bridge_journal.Journal(self.store)
        journal.reserve(self.job_id, "http://127.0.0.1:8787", self.fixture.spec)
        with self.assertRaises(ResearchError):
            jobs.claim(self.job_id)
        with bridge_journal.exclusive(self.store):
            with self.assertRaises(ResearchError):
                with bridge_journal.exclusive(self.store):
                    self.fail("second process acquired lock")

    def test_restart_at_reserved_or_running_never_executes(self):
        journal = bridge_journal.Journal(self.store)
        journal.reserve(self.job_id, "http://127.0.0.1:8787", self.fixture.spec)
        with patch.object(codex_runner.RunNightlyJob, "execute") as runner:
            self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
            runner.assert_not_called()
        self.assertEqual(self.client.calls, [])

    def test_heartbeat_loss_stops_real_synthetic_process(self):

        def quick_failure(monitor):
            # 固定待ちだと遅いCIでは起動前に止まり、実プロセス停止を検証できない。
            # Codexの起動（pid記録）を待ってからハートビート喪失を起こす。
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not monitor.stopped.is_set():
                if "pid" in (NightlyJobs(self.store).get(self.job_id)["result"] or {}):
                    break
                time.sleep(0.05)
            monitor.failed.set()

        with patch.object(cloud_bridge.Monitor, "_loop", quick_failure):
            result = self.run_bridge("slow")
        self.assertEqual(result["status"], "UNKNOWN")
        job = NightlyJobs(self.store).get(self.job_id)
        self.assertEqual(job["status"], "CANCELLED")
        self.assertIsNotNone(job["result"]["exit_code"])

    def test_local_scope_and_confirmation_before_claim(self):
        with self.assertRaises(ResearchError):
            build_container(self.store).get(cloud_bridge.RunCloudJob).execute(
                self.job_id, self.config, client=self.client
            )
        self.assertEqual(self.client.calls, [])
        data = json.loads(self.config.read_text())
        data["projects"] = {"other": data["projects"]["synthetic"]}
        self.config.write_text(canonical(data))
        with self.assertRaises(ResearchError):
            self.run_bridge()
        self.assertNotIn("claim", self.client.calls)

    def test_config_rejects_credential_and_remote_http(self):
        data = json.loads(self.config.read_text())
        for url in [
            "http://example.com",
            "https://user:secret@example.com",
            "https://example.com/path",
        ]:
            data["base_url"] = url
            self.config.write_text(canonical(data))
            with self.assertRaises(ResearchError):
                cloudflare_client.configuration(self.config)

    def test_manual_resolution_requires_both_ledgers_terminal(self):
        self.client.drop = "start"
        self.run_bridge()
        self.client.drop = None
        with self.assertRaises(ResearchError):
            build_container(self.store).get(cloud_bridge.ResolveCloudJob).execute(
                self.job_id, self.config, "Confirmed stopped", client=self.client
            )
        NightlyJobs(self.store).resolve(self.job_id, "Confirmed no process started")
        with self.assertRaises(ResearchError):
            build_container(self.store).get(cloud_bridge.ResolveCloudJob).execute(
                self.job_id, self.config, "Confirmed stopped", client=self.client
            )
        self.client.state = "FAILED"
        self.assertEqual(
            build_container(self.store)
            .get(cloud_bridge.ResolveCloudJob)
            .execute(self.job_id, self.config, "Both ledgers verified", client=self.client)[
                "status"
            ],
            "ACK",
        )
        self.assertEqual(self.run_bridge()["status"], "ACK")
        self.assertEqual(self.client.calls.count("start"), 1)

    def test_revision_changed_in_claim_response_never_starts(self):
        original = self.client.request

        def request(path, payload=None):
            response = original(path, payload)
            if path.endswith("/claim"):
                response["job"]["spec"] = {**self.client.spec, "task_revision": 99}
            return response

        with patch.object(self.client, "request", request):
            self.assertEqual(self.run_bridge()["status"], "UNKNOWN")
        self.assertNotIn("start", self.client.calls)

    def test_sleep_wall_clock_expiry_stops_without_waiting_for_heartbeat(self):
        self.client.state = "RUNNING"
        monitor = cloud_bridge.Monitor(
            self.client,
            self.job_id,
            "a" * 64,
            self.fixture.spec,
            cloudflare_client.configuration(self.config),
        )
        monitor.beat()
        self.assertFalse(monitor.cancelled())
        with patch.object(cloud_bridge.time, "time", return_value=time.time() + 120):
            self.assertTrue(monitor.cancelled())

    def test_secret_not_in_codex_environment(self):
        with patch.dict("os.environ", {"RESEARCH_OS_MAC_TOKEN": "secret-value"}):
            self.assertNotIn("RESEARCH_OS_MAC_TOKEN", vcs.environment())

    def test_local_evidence_tamper_blocks_receipt(self):
        self.client.drop = "finish"
        self.run_bridge()
        with self.store.connection() as db:
            db.execute("UPDATE cloud_bridge SET evidence_json='{}'")
            db.commit()
        self.client.drop = None
        with self.assertRaises(ResearchError):
            self.run_bridge()

    def test_wrong_endpoint_cannot_receive_saved_token(self):
        self.client.drop = "finish"
        self.run_bridge()
        data = json.loads(self.config.read_text())
        data["base_url"] = "https://other.example"
        self.config.write_text(canonical(data))
        with self.assertRaises(ResearchError):
            self.run_bridge()


if __name__ == "__main__":
    unittest.main()
