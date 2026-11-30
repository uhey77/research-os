"""実験（実行の試行・実行仕様・時間予約）のドメインのルール。DB・外部プロセスを使わない。"""

import unittest

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.execution import ExecutionAttempt, ExecutionStatus
from research_os.domain.models.experiment.proposal import ExperimentProposal
from research_os.domain.models.experiment.reservation import Reservation

T0 = "2099-01-01T00:00:00+00:00"
T1 = "2099-01-01T00:01:00+00:00"


class ExecutionAttemptTests(unittest.TestCase):
    def start(self, **flags):
        values = {"has_unsettled": False, "has_same_spec": False} | flags
        return ExecutionAttempt.start(attempt_id="a1", spec_hash="h", now=T0, **values)

    def test_only_one_unsettled_attempt_and_no_resubmission(self):
        with self.assertRaisesRegex(ResearchError, "未完了または未照合"):
            self.start(has_unsettled=True, has_same_spec=True)
        with self.assertRaisesRegex(ResearchError, "同じ仕様の再投入"):
            self.start(has_same_spec=True)
        attempt = self.start()
        self.assertEqual(attempt.status, ExecutionStatus.STARTING)
        self.assertEqual(attempt.run_key, "*")
        self.assertEqual(attempt.pull_events(), [])

    def test_record_sets_finish_time_only_when_finished(self):
        attempt = self.start()
        attempt.record(status="RUNNING", detail="起動", exit_code=None, now=T1)
        self.assertIsNone(attempt.finished_at)
        attempt.record(status="COLLECTING", detail="終了", exit_code=0, now=T1)
        self.assertEqual(attempt.finished_at, T1)
        self.assertEqual(attempt.exit_code, 0)
        self.assertEqual(attempt.pull_events(), [("RUNNING", "起動"), ("COLLECTING", "終了")])

    def test_dict_keeps_ledger_columns(self):
        self.assertEqual(
            list(self.start().to_dict()),
            [
                "attempt_id",
                "spec_hash",
                "run_key",
                "status",
                "started_at",
                "finished_at",
                "exit_code",
                "detail",
            ],
        )


class ProposalTests(unittest.TestCase):
    def proposal(self, question="q"):
        spec = {"project_id": "p", "experiment_id": "e", "revision": 1, "question": question}
        return ExperimentProposal.from_spec(spec, T0)

    def test_same_revision_cannot_change_spec(self):
        first = self.proposal()
        first.ensure_unchanged(None)
        first.ensure_unchanged(self.proposal())
        with self.assertRaisesRegex(ResearchError, "revisionを増やして"):
            self.proposal("別の問い").ensure_unchanged(first)

    def test_proposal_is_immutable(self):
        with self.assertRaises(ValueError):
            # 不変であることを確かめるため、わざと型に反する代入をする
            self.proposal().spec_hash = "changed"  # type: ignore[misc]


class ReservationTests(unittest.TestCase):
    def reserve(self, **changes):
        values = {
            "spec_hash": "h",
            "day": "2099-01-01",
            "seconds": 600,
            "daily_seconds": 3600,
            "used": 0,
            "has_open": False,
            "has_same_spec": False,
            "now": T0,
        } | changes
        return Reservation.reserve(**values)

    def test_daily_budget_open_reservation_and_duplicates(self):
        with self.assertRaisesRegex(ResearchError, "未完了の予約"):
            self.reserve(has_open=True)
        with self.assertRaisesRegex(ResearchError, "実験時間上限"):
            self.reserve(used=3001)
        self.assertEqual(self.reserve(used=3000).status, "RESERVED")
        with self.assertRaisesRegex(ResearchError, "予約済み"):
            self.reserve(has_same_spec=True)

    def test_settle_keeps_charged_seconds(self):
        reservation = self.reserve()
        reservation.settle("FAILED")
        self.assertEqual((reservation.status, reservation.seconds), ("FAILED", 600))


if __name__ == "__main__":
    unittest.main()
