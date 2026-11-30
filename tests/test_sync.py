import unittest
from unittest.mock import patch

import test_notion_export
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.usecase.delivery.outbox import Outbox
from research_os.usecase.delivery.send_to_slack import SendToSlack
from research_os.usecase.delivery.sync import NotifySlack, PrepareSync


class SyncTests(unittest.TestCase):
    def setUp(self):
        fixture = test_notion_export.NotionExportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store = fixture.store
        self.source = fixture.source_id
        self.research = fixture.research_id
        self.ledger = Outbox(self.store)

    def prepare(self):
        return (
            build_container(self.store)
            .get(PrepareSync)
            .execute("notion:test", self.source, self.research, "slack:test")[0]
        )

    def saved(self):
        self.prepare()
        event = self.ledger.claim("notion:test")
        self.ledger.finish(
            event["event_id"], event["attempt_token"], "SUCCEEDED", external_id=self.source
        )

    def test_no_slack_before_notion_saved(self):
        self.assertEqual(self.prepare()["action"], "NOTION_DELIVERY_REQUIRED")
        self.assertEqual(len(self.ledger.list()), 1)
        slack = self.ledger.enqueue("dclg", "DCLG-2026-09-20-UNIT-COMPARISON", "slack:test")
        with patch.object(SendToSlack, "execute") as send:
            with self.assertRaises(ResearchError):
                build_container(self.store).get(NotifySlack).execute(
                    slack["event_id"], "notion:test"
                )
            send.assert_not_called()

    def test_receipt_unlocks_notification_with_correct_link(self):
        self.saved()
        item = self.prepare()
        self.assertEqual(item["action"], "SLACK_DELIVERY_REQUIRED")
        self.assertEqual(item, self.prepare())
        with patch.object(SendToSlack, "execute") as send:
            build_container(self.store).get(NotifySlack).execute(
                item["slack_event_id"], "notion:test"
            )
            self.assertEqual(send.call_args.kwargs["event_id"], item["slack_event_id"])
            self.assertEqual(
                send.call_args.kwargs["notion_url"],
                "https://www.notion.so/" + self.source.replace("-", ""),
            )

    def test_completed_pair_is_not_requeued(self):
        self.saved()
        item = self.prepare()
        event = self.ledger.claim("slack:test", event_id=item["slack_event_id"])
        self.ledger.acknowledge_webhook(event["event_id"], event["attempt_token"], "ok")
        self.assertEqual(self.prepare()["action"], "DONE")
        self.assertEqual(len(self.ledger.list()), 2)

    def test_unknown_blocks_notification(self):
        self.prepare()
        event = self.ledger.claim("notion:test")
        self.ledger.finish(event["event_id"], event["attempt_token"], "UNKNOWN")
        self.assertEqual(self.prepare()["action"], "NEEDS_RECONCILIATION")
        self.assertEqual(len(self.ledger.list()), 1)

    def test_claim_does_not_select_another_event(self):
        self.prepare()
        self.assertIsNone(self.ledger.claim("notion:test", event_id="nonexistent"))
        self.assertEqual(self.ledger.list()[0]["attempts"], 0)

    def test_wrong_notion_destination_cannot_unlock(self):
        self.saved()
        item = self.prepare()
        with self.assertRaises(ResearchError):
            build_container(self.store).get(NotifySlack).execute(
                item["slack_event_id"], "notion:other"
            )
