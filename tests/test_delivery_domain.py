"""配送のドメインのルール。DB・外部サービスを使わない。"""

import json
import unittest

from research_os.domain.models.delivery.delivery import Delivery
from research_os.domain.models.delivery.rules import build_payload, validate_destination
from research_os.domain.models.delivery.status import DeliveryStatus
from research_os.domain.models.errors import ResearchError
from research_os.domain.services.delivery_selection import select_next_delivery

T0 = "2099-01-01T00:00:00+00:00"
T1 = "2099-01-01T00:01:00+00:00"
T2 = "2099-01-01T00:02:00+00:00"


def record(revision=1):
    return {
        "spec": {"revision": revision, "question": "q", "evaluation": {"metric": "m"}},
        "summary": {"runs": [{"value": 1, "source_path": "/local/secret"}]},
        "snapshot_hash": f"hash-{revision}",
        "record_type": "result",
        "imported_at": T0,
    }


def delivery(destination="notion:research", revision=1, *, event_id=None, now=T0):
    event, payload = build_payload(record(revision), destination, "p", "e")
    return Delivery.enqueue(
        event_id=event_id or event,
        destination=destination,
        project_id="p",
        experiment_id="e",
        record=record(revision),
        payload=payload,
        now=now,
    )


class FakeDeliveries:
    def __init__(self, blocked=()):
        self.blocked = set(blocked)

    def exists_with_status(self, key, statuses):
        return key in self.blocked


class PayloadTests(unittest.TestCase):
    def test_payload_drops_local_paths_and_is_stable(self):
        first, payload = build_payload(record(), "notion:research", "p", "e")
        second, _ = build_payload(record(), "notion:research", "p", "e")
        self.assertEqual(first, second)
        self.assertEqual(payload["event_id"], first)
        self.assertNotIn("source_path", json.dumps(payload))
        other, _ = build_payload(record(), "slack:research", "p", "e")
        self.assertNotEqual(first, other)

    def test_destination_alias_format(self):
        validate_destination("notion:research")
        validate_destination("slack:daily_1")
        for bad in ["email:x", "notion:", "slack:a b", "notion:" + "x" * 65]:
            with self.assertRaisesRegex(ResearchError, "配送先は"):
                validate_destination(bad)


class DeliveryTests(unittest.TestCase):
    def started(self, destination="notion:research"):
        item = delivery(destination)
        item.start_attempt(token="tok", lease_until=T1, now=T0)
        return item

    def test_attempt_is_recorded_and_counted(self):
        item = self.started()
        self.assertEqual(item.status, DeliveryStatus.IN_FLIGHT)
        self.assertEqual(item.attempts, 1)
        self.assertEqual([a.token for a in item.history], ["tok"])

    def test_finish_requires_current_attempt_and_external_id(self):
        item = self.started()
        kwargs = {"detail": "", "available_at": T1, "now": T1, "target_external_id": None}
        with self.assertRaisesRegex(ResearchError, "現在の配送試行と一致しません"):
            item.finish(token="old", outcome="SUCCEEDED", external_id="page", **kwargs)
        with self.assertRaisesRegex(ResearchError, "確認済みの外部ID"):
            item.finish(token="tok", outcome="SUCCEEDED", external_id=None, **kwargs)
        with self.assertRaisesRegex(ResearchError, "不正な配送結果"):
            item.finish(token="tok", outcome="DONE", external_id="page", **kwargs)
        mapped = item.finish(token="tok", outcome="SUCCEEDED", external_id="page", **kwargs)
        self.assertEqual(mapped, "page")
        self.assertEqual(item.status, DeliveryStatus.SUCCEEDED)
        self.assertIsNone(item.lease_until)
        self.assertEqual(item.history[-1].outcome, "SUCCEEDED")

    def test_notion_page_must_match_existing_mapping(self):
        item = self.started()
        with self.assertRaisesRegex(ResearchError, "既存のNotionページID"):
            item.finish(
                token="tok",
                outcome="SUCCEEDED",
                external_id="new",
                detail="",
                available_at=T1,
                now=T1,
                target_external_id="old",
            )

    def test_failed_outcome_keeps_no_external_id(self):
        item = self.started()
        mapped = item.finish(
            token="tok",
            outcome="FAILED",
            external_id="ignored",
            detail="未配送",
            available_at=T2,
            now=T1,
            target_external_id=None,
        )
        self.assertIsNone(mapped)
        self.assertIsNone(item.external_id)
        self.assertEqual(item.available_at, T2)

    def test_webhook_acknowledgement_is_for_slack_only(self):
        with self.assertRaisesRegex(ResearchError, "Slack配送試行"):
            self.started("notion:research").acknowledge_webhook(token="tok", detail="", now=T1)
        item = self.started("slack:daily")
        item.acknowledge_webhook(token="tok", detail="200", now=T1)
        self.assertEqual(item.status, DeliveryStatus.SUCCEEDED)
        self.assertIn("slack_webhook_ack", item.history[-1].detail or "")

    def test_expired_lease_becomes_unknown_and_resolution_keeps_previous(self):
        item = self.started()
        self.assertFalse(item.lease_expired(T0))
        self.assertTrue(item.lease_expired(T1))
        item.expire_lease(T1)
        self.assertEqual(item.status, DeliveryStatus.UNKNOWN)
        with self.assertRaisesRegex(ResearchError, "照合の根拠"):
            Delivery.check_resolution("FAILED", " ")
        with self.assertRaisesRegex(ResearchError, "SUCCEEDEDまたはFAILED"):
            Delivery.check_resolution("UNKNOWN", "確認済み")
        item.resolve(
            outcome="FAILED", note="送信先に無し", external_id=None, now=T2, target_external_id=None
        )
        self.assertEqual(item.status, DeliveryStatus.FAILED)
        detail = json.loads(json.loads(item.history[-1].detail or "")["note"])
        self.assertEqual(detail["previous"]["outcome"], "UNKNOWN")
        self.assertEqual(detail["reconciliation"], "送信先に無し")

    def test_only_unknown_can_be_resolved(self):
        with self.assertRaisesRegex(ResearchError, "UNKNOWNだけ"):
            self.started().resolve(
                outcome="FAILED", note="x", external_id=None, now=T1, target_external_id=None
            )

    def test_retry_returns_failed_to_queue_unless_newer_revision_exists(self):
        item = delivery()
        with self.assertRaisesRegex(ResearchError, "FAILEDだけ"):
            item.retry(latest_revision=1, now=T1)
        item.status = DeliveryStatus.FAILED
        item.retry(latest_revision=1, now=T1)
        self.assertEqual(item.status, DeliveryStatus.PENDING)
        item.status = DeliveryStatus.FAILED
        item.retry(latest_revision=2, now=T1)
        self.assertEqual(item.status, DeliveryStatus.SUPERSEDED)

    def test_stale_only_while_unsent(self):
        item = delivery()
        self.assertFalse(item.is_stale(1))
        self.assertTrue(item.is_stale(2))
        item.start_attempt(token="tok", lease_until=T1, now=T0)
        self.assertFalse(item.is_stale(2))


class SelectionTests(unittest.TestCase):
    def test_skips_not_yet_available_and_blocked_experiments(self):
        later = delivery(event_id="later", now=T2)
        blocked = delivery(event_id="blocked")
        blocked.experiment_id = "busy"
        ready = delivery(event_id="ready")
        chosen = select_next_delivery(
            [later, blocked, ready],
            deliveries=FakeDeliveries({blocked.key}),
            now=T1,
        )
        self.assertIs(chosen, ready)

    def test_event_filter_and_empty_result(self):
        items = [delivery(event_id="a"), delivery(event_id="b")]
        chosen = select_next_delivery(items, deliveries=FakeDeliveries(), now=T1, event_id="b")
        self.assertEqual(chosen.event_id, "b")
        self.assertIsNone(
            select_next_delivery(items, deliveries=FakeDeliveries(), now=T1, event_id="z")
        )


if __name__ == "__main__":
    unittest.main()
