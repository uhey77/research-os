"""夜間ジョブのドメインのルール。DB・外部プロセスを使わない。"""

import unittest
from datetime import UTC, datetime, timedelta

from research_os.domain.models.cloud_bridge.entry import BridgeEntry
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.job import LEASE_SECONDS, NightlyJob
from research_os.domain.models.nightly_job.status import JobStatus
from research_os.domain.services.nightly_job_claim import claim_nightly_job

START = datetime(2099, 1, 1, 1, 0, tzinfo=UTC)


def spec(**changes):
    value = {
        "schema_version": 1,
        "job_id": "night-001",
        "project_id": "synthetic",
        "scheduled_date": "2099-01-01",
        "kind": "nightly",
        "task_id": "task-001",
        "task_revision": 1,
        "objective": "合成Task",
        "rationale": "外部送信なし",
        "acceptance_criteria": "差分を記録する",
        "not_before": START.isoformat(),
        "deadline": (START + timedelta(hours=5)).isoformat(),
        "weekly": False,
        "repository": "/tmp/synthetic",
        "code_commit": "0" * 40,
    }
    return value | changes


class FakeJobs:
    def __init__(self, active=False):
        self.active = active

    def exists_with_status(self, statuses):
        return self.active


class NightlyJobTests(unittest.TestCase):
    def setUp(self):
        self.job = NightlyJob.register(spec())
        self.now = START.timestamp() + 1

    def claimed(self):
        self.job.claim(now=self.now, token="token", others_active=False)
        self.job.pull_events()
        return self.job

    def test_register_records_pending_event(self):
        self.assertEqual(self.job.status, JobStatus.PENDING)
        status, detail = self.job.pull_events()[0]
        self.assertEqual(status, "PENDING")
        self.assertIn('"job_id":"night-001"', detail)
        self.assertEqual(self.job.pull_events(), [])

    def test_claim_issues_token_and_lease(self):
        self.claimed()
        self.assertEqual(self.job.status, JobStatus.CLAIMED)
        self.assertEqual(self.job.attempt_token, "token")
        self.assertEqual(self.job.lease_until, self.now + LEASE_SECONDS)

    def test_claim_before_start_is_rejected(self):
        with self.assertRaisesRegex(ResearchError, "開始日時より前"):
            self.job.claim(now=START.timestamp() - 1, token="t", others_active=False)
        self.assertEqual(self.job.status, JobStatus.PENDING)

    def test_claim_after_deadline_holds_without_checking_other_jobs(self):
        late = (START + timedelta(hours=6)).timestamp()
        self.job.claim(now=late, token="t", others_active=True)
        self.assertEqual(self.job.status, JobStatus.HELD)
        self.assertIsNone(self.job.attempt_token)

    def test_claim_while_another_job_is_active_is_rejected(self):
        with self.assertRaisesRegex(ResearchError, "実行中・報告待ち・未照合"):
            self.job.claim(now=self.now, token="t", others_active=True)

    def test_claim_is_not_repeated(self):
        self.claimed()
        with self.assertRaisesRegex(ResearchError, "待機中のジョブだけ"):
            self.job.claim(now=self.now, token="other", others_active=False)

    def test_advance_requires_current_token_and_allowed_transition(self):
        self.claimed()
        for token, status in [(None, "RUNNING"), ("old", "RUNNING"), ("token", "COMPLETED")]:
            with self.assertRaisesRegex(ResearchError, "古い試行トークン"):
                self.job.advance(token=token, status=status, detail="", result=None, now=self.now)
        self.job.advance(token="token", status="RUNNING", detail="起動", result=None, now=self.now)
        self.assertEqual(self.job.status, JobStatus.RUNNING)
        self.job.advance(
            token="token", status="REPORT_PENDING", detail="報告", result={"a": 1}, now=self.now
        )
        self.assertIsNone(self.job.lease_until)
        self.assertEqual(self.job.result, {"a": 1})
        self.assertEqual(self.job.pull_events(), [("RUNNING", "起動"), ("REPORT_PENDING", "報告")])

    def test_cancel_request_blocks_progress_but_allows_stop(self):
        self.claimed()
        self.job.request_cancel()
        self.assertEqual(self.job.status, JobStatus.CLAIMED)
        self.assertTrue(self.job.cancel_requested)
        with self.assertRaisesRegex(ResearchError, "取消要求済み"):
            self.job.advance(token="token", status="RUNNING", detail="", result=None, now=self.now)
        self.job.advance(
            token="token", status="CANCELLED", detail="停止", result=None, now=self.now
        )
        self.assertEqual(self.job.status, JobStatus.CANCELLED)

    def test_cancel_closes_waiting_job_immediately(self):
        self.job.request_cancel()
        self.assertEqual(self.job.status, JobStatus.CANCELLED)

    def test_heartbeat_requires_owner(self):
        self.claimed()
        with self.assertRaisesRegex(ResearchError, "所有権を失いました"):
            self.job.heartbeat(token="old", now=self.now)
        self.job.heartbeat(token="token", now=self.now + 30)
        self.assertEqual(self.job.lease_until, self.now + 30 + LEASE_SECONDS)

    def test_expired_lease_becomes_unknown_and_only_note_resolves_it(self):
        self.claimed()
        self.assertFalse(self.job.lease_expired(self.now))
        self.assertTrue(self.job.lease_expired(self.now + LEASE_SECONDS))
        self.job.expire_lease()
        self.assertEqual(self.job.status, JobStatus.UNKNOWN)
        self.job.resolve("旧プロセスの停止を確認")
        self.assertEqual(self.job.status, JobStatus.FAILED)
        with self.assertRaisesRegex(ResearchError, "UNKNOWNのジョブだけ"):
            self.job.resolve("再度")

    def test_interrupted_bridge_quarantines_unfinished_job_only(self):
        self.assertTrue(self.job.quarantine_interrupted())
        self.assertEqual(self.job.status, JobStatus.UNKNOWN)
        self.assertFalse(self.job.quarantine_interrupted())
        self.assertEqual(self.job.pull_events()[1:], [])

    def test_revise_requires_waiting_job_and_newer_revision(self):
        with self.assertRaisesRegex(ResearchError, "revisionを増やして"):
            self.job.revise(spec())
        self.job.revise(spec(task_revision=2))
        self.assertEqual(self.job.spec["task_revision"], 2)
        with self.assertRaisesRegex(ResearchError, "revisionを増やして"):
            self.job.revise(spec(task_revision=3, task_id="task-002"))

    def test_daily_is_attached_only_to_expected_finished_state(self):
        self.job.request_cancel()
        with self.assertRaisesRegex(ResearchError, "状態が変わりました"):
            self.job.attach_daily(expected_status="COMPLETED", daily_result={})
        self.job.attach_daily(expected_status="CANCELLED", daily_result={"ok": True})
        self.assertEqual(self.job.result, {"daily": {"ok": True}})


class ClaimServiceTests(unittest.TestCase):
    def setUp(self):
        self.job = NightlyJob.register(spec())
        self.now = START.timestamp() + 1

    def claim(self, entries, *, cloud_reserved=False):
        claim_nightly_job(
            self.job,
            bridge_entries=entries,
            cloud_reserved=cloud_reserved,
            jobs=FakeJobs(),
            now=self.now,
            token="t",
        )

    def test_unsettled_bridge_blocks_local_claim(self):
        with self.assertRaisesRegex(ResearchError, "nightly cloud-run"):
            self.claim([BridgeEntry(job_id="other", phase="STARTED")])
        with self.assertRaisesRegex(ResearchError, "nightly cloud-run"):
            self.claim([BridgeEntry(job_id="night-001", phase="RESERVED")])

    def test_cloud_reservation_for_this_job_allows_claim(self):
        self.claim([BridgeEntry(job_id="night-001", phase="RESERVED")], cloud_reserved=True)
        self.assertEqual(self.job.status, JobStatus.CLAIMED)


if __name__ == "__main__":
    unittest.main()
