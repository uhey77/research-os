"""Polling selection, launchd configuration, and credential handling."""

import json
import os
import plistlib
import time
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import test_cloud_bridge
from ledgers import NightlyJobs
from research_os.controllers.container import build_container
from research_os.controllers.services import nightly_service
from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.cloudflare import bridge_journal, cloudflare_client
from research_os.infrastructures.launchd import nightly_launchd
from research_os.usecase.nightly import cloud_bridge, cloud_poll


def register_in_daily(store, spec):
    """Slack Dailyの「登録」が完了した状態を記録する。"""
    with store.connection() as db:
        db.execute(
            "INSERT INTO slack_proposals (thread_ts, body_json, status, task_id, task_revision,"
            " commit_sha, job_id, created_at, updated_at)"
            " VALUES ('1.1', '{}', 'REGISTERED', ?, ?, ?, ?, '', '')",
            (spec["task_id"], spec["task_revision"], spec["code_commit"], spec["job_id"]),
        )
        db.commit()


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.base = test_cloud_bridge.BridgeTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.fixture = self.base.fixture
        self.store, self.config = self.base.store, self.base.config
        self.task = self.base.client.spec.copy()
        self.rows = [{"spec": self.task, "status": "PENDING", "cancel_requested": False}]
        self.register_in_daily(self.task)
        self.client = self.base.client
        self.original = self.client.request
        self.calls = []

        def request(path, payload=None):
            self.calls.append(path)
            if path.startswith("jobs?"):
                return {"jobs": self.rows, "next_cursor": None}
            return self.original(path, payload)

        self.mock = patch.object(self.client, "request", request)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def register_in_daily(self, spec):
        register_in_daily(self.store, spec)

    def poll(self):
        return (
            build_container(self.store)
            .get(cloud_poll.PollCloudJobs)
            .execute(
                self.config,
                executable=str(self.fixture.fake()),
                subscription_only_confirmed=True,
                client=self.client,
            )
        )

    def test_due_job_runs_once_and_next_poll_is_idle(self):
        self.assertEqual(self.poll()["status"], "ACK")
        self.assertEqual(self.poll()["status"], "IDLE")
        self.assertEqual(self.client.calls.count("start"), 1)

    def test_changed_task_after_listing_is_not_started(self):
        old = self.original

        def request(path, payload=None):
            response = old(path, payload)
            response["job"]["spec"] = {**response["job"]["spec"], "task_revision": 2}
            return response

        self.original = request
        with self.assertRaises(ResearchError):
            self.poll()
        self.assertNotIn("claim", self.client.calls)

    def test_idle_does_not_run_codex(self):
        self.rows = []
        with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
            self.assertEqual(self.poll()["status"], "IDLE")
            runner.assert_not_called()

    def test_task_not_registered_in_daily_is_not_run(self):
        with self.store.connection() as db:
            db.execute("DELETE FROM slack_proposals")
            db.commit()
        with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
            result = self.poll()
            runner.assert_not_called()
        self.assertEqual(result["status"], "IDLE")
        self.assertEqual(result["skipped_not_registered_in_daily"], 1)
        self.assertNotIn("claim", self.client.calls)

    def test_other_revision_than_daily_registration_is_not_run(self):
        # Daily登録後にCLIなど別経路で訂正されたrevisionは実行しない。
        self.task["task_revision"] += 1
        with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
            self.assertEqual(self.poll()["status"], "IDLE")
            runner.assert_not_called()

    def test_past_day_is_not_backfilled_even_with_future_deadline(self):
        self.task["scheduled_date"] = (datetime.now(UTC) - timedelta(days=2)).date().isoformat()
        self.task["not_before"] = self.task["scheduled_date"] + "T01:00:00+09:00"
        with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
            self.assertEqual(self.poll()["status"], "IDLE")
            runner.assert_not_called()

    def test_future_start_is_not_run(self):
        now = time.time()
        self.task["not_before"] = datetime.fromtimestamp(now + 600, UTC).isoformat()
        self.task["scheduled_date"] = datetime.fromtimestamp(now + 600, JST).date().isoformat()
        with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
            self.assertEqual(self.poll()["status"], "IDLE")
            runner.assert_not_called()

    def test_pending_receipt_replays_without_list_or_execution(self):
        self.client.drop = "finish"
        self.assertEqual(self.poll()["status"], "FINISH_PENDING")
        self.calls.clear()
        self.client.drop = None
        self.assertEqual(self.poll()["status"], "ACK")
        self.assertEqual(self.calls, ["jobs/" + self.task["job_id"] + "/finish"])
        self.assertEqual(self.client.calls.count("start"), 1)

    def test_unknown_blocks_new_work(self):
        self.client.drop = "start"
        self.assertEqual(self.poll()["status"], "UNKNOWN")
        self.calls.clear()
        self.assertEqual(self.poll()["status"], "UNKNOWN")
        self.assertEqual(self.calls, [])

    def test_local_active_blocks_remote_requests(self):
        jobs = NightlyJobs(self.store)
        jobs.register(self.fixture.spec_file)
        jobs.claim(self.task["job_id"])
        self.assertEqual(self.poll()["status"], "BLOCKED")
        self.assertEqual(self.calls, [])

    def test_active_bridge_lock_is_not_quarantined(self):
        with bridge_journal.exclusive(self.store):
            with self.assertRaises(ResearchError):
                self.poll()
        self.assertEqual(self.calls, [])

    def test_bad_cursor_fails_without_partial_selection(self):
        with patch.object(
            self.client, "request", return_value={"jobs": self.rows, "next_cursor": "same"}
        ):
            with patch.object(cloud_bridge.RunCloudJob, "execute") as runner:
                with self.assertRaises(ResearchError):
                    self.poll()
                runner.assert_not_called()

    def test_foreign_project_is_rejected(self):
        self.task["project_id"] = "private"
        with self.assertRaises(ResearchError):
            self.poll()
        self.assertNotIn("start", self.client.calls)

    def test_plist_has_bounded_schedule_and_no_secret(self):
        token = self.fixture.root / "token"
        secret = "synthetic-only-" * 4
        token.write_text(secret)
        token.chmod(0o600)
        output = self.fixture.root / "test.plist"
        result = nightly_launchd.launchd_write(
            self.store,
            self.config,
            token,
            output,
            executable=str(self.fixture.fake()),
            subscription_only_confirmed=True,
        )
        self.assertFalse(result["installed"])
        data = plistlib.loads(output.read_bytes())
        self.assertEqual(data["StartInterval"], 60)
        self.assertNotIn("KeepAlive", data)
        self.assertEqual(data["ExitTimeOut"], 30)
        self.assertNotIn(secret, output.read_text())
        self.assertIn(str(token), data["ProgramArguments"])
        self.assertNotIn("--publish-daily", data["ProgramArguments"])
        published = self.fixture.root / "publish.plist"
        nightly_launchd.launchd_write(
            self.store,
            self.config,
            token,
            published,
            executable=str(self.fixture.fake()),
            subscription_only_confirmed=True,
            publish=True,
        )
        self.assertIn("--publish-daily", plistlib.loads(published.read_bytes())["ProgramArguments"])
        with self.assertRaises(ResearchError):
            nightly_launchd.launchd_write(
                self.store,
                self.config,
                token,
                output,
                executable=str(self.fixture.fake()),
                subscription_only_confirmed=True,
            )

    def test_secret_file_rejects_shared_permissions_and_symlinks(self):
        token = self.fixture.root / "token"
        token.write_text("synthetic-only-" * 4)
        token.chmod(0o644)
        with self.assertRaises(ResearchError):
            cloudflare_client.token_file(token)
        token.chmod(0o600)
        link = self.fixture.root / "token-link"
        link.symlink_to(token)
        with self.assertRaises(ResearchError):
            cloudflare_client.token_file(link)
        self.assertTrue(cloudflare_client.token_file(token))

    def test_entrypoint_records_idle_without_exporting_secret(self):
        token = self.fixture.root / "token"
        token.write_text("synthetic-only-" * 4)
        token.chmod(0o600)
        with patch.object(cloud_poll.PollCloudJobs, "execute", return_value={"status": "IDLE"}):
            code = nightly_service.main(
                [
                    "--state-dir",
                    str(self.store.root),
                    "--config",
                    str(self.config),
                    "--token-file",
                    str(token),
                    "--subscription-only-confirmed",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads((self.store.root / "service-status.json").read_text())["status"], "IDLE"
        )
        self.assertNotIn("RESEARCH_OS_MAC_TOKEN", os.environ)


if __name__ == "__main__":
    unittest.main()
