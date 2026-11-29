import contextlib
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from research_os.controllers.cli import main
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.sqlite.outbox import Outbox
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.records.backup import create_backup, restore_backup


class OutboxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        shutil.copytree(Path(__file__).parents[1] / "examples/historical", self.source)
        self.store = Store(self.root / "state")
        self.outbox = Outbox(self.store)
        self.record, _ = self.store.import_results(self.source / "import.json")

    def enqueue(self, destination="notion:test"):
        return self.outbox.enqueue("synthetic-demo", "DEMO-001", destination)

    def revision(self):
        path = self.source / "import.json"
        spec = json.loads(path.read_text())
        spec["revision"] += 1
        path.write_text(json.dumps(spec))
        self.store.import_results(path)

    def finish(self, item, outcome, **kwargs):
        return self.outbox.finish(item["event_id"], item["attempt_token"], outcome, **kwargs)

    def test_explicit_enqueue_is_idempotent_and_portable(self):
        self.assertEqual(self.outbox.list(), [])
        item = self.enqueue()
        self.assertEqual(item, self.enqueue())
        self.assertEqual(item["payload"]["record_type"], "HISTORICAL_IMPORT")
        self.assertIsNone(item["payload"]["approval_reference"])
        self.assertNotIn(str(self.store.root), json.dumps(item["payload"]))
        self.assertNotIn(str(self.source), json.dumps(item["payload"]))
        self.assertEqual(len(self.outbox.list()), 1)

    def test_success_and_failure_are_independent_per_destination(self):
        notion = self.enqueue()
        slack = self.enqueue("slack:test")
        self.finish(self.outbox.claim("notion:test"), "SUCCEEDED", external_id="page-1")
        self.finish(self.outbox.claim("slack:test"), "FAILED", detail="confirmed rejection")
        self.outbox.retry(slack["event_id"])
        self.assertIsNone(self.outbox.claim("notion:test"))
        item = self.outbox.claim("slack:test")
        self.assertEqual(item["attempts"], 2)
        self.assertEqual(item["event_id"], slack["event_id"])
        self.assertEqual(item["history"][0]["outcome"], "FAILED")
        self.assertEqual(self.enqueue()["event_id"], notion["event_id"])
        self.store.verify(self.record)

    def test_concurrent_claims_have_one_owner(self):
        self.enqueue()
        barrier = Barrier(2)

        def claim():
            barrier.wait()
            return Outbox(Store(self.store.root)).claim("notion:test")

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim) for _ in range(2)]
            results = [future.result() for future in futures]
        self.assertEqual(sum(item is not None for item in results), 1)
        self.assertEqual(self.outbox.list()[0]["attempts"], 1)

    def test_unknown_blocks_retry_and_new_revision_until_reconciled(self):
        self.enqueue()
        item = self.outbox.claim("notion:test")
        self.finish(item, "UNKNOWN", detail="timeout after request")
        with self.assertRaises(ResearchError):
            self.outbox.retry(item["event_id"])
        self.revision()
        self.enqueue()
        self.assertIsNone(self.outbox.claim("notion:test"))
        self.outbox.resolve(item["event_id"], "SUCCEEDED", "sender stopped; page found", "page-1")
        latest = self.outbox.claim("notion:test")
        self.assertEqual(latest["revision"], 2)
        self.assertEqual(latest["target_external_id"], "page-1")
        with self.assertRaises(ResearchError):
            self.finish(latest, "SUCCEEDED", external_id="different-page")
        self.finish(latest, "SUCCEEDED", external_id="page-1")

    def test_expired_claim_is_unknown_and_late_receipt_is_rejected(self):
        self.enqueue()
        item = self.outbox.claim("notion:test", lease_seconds=0)
        self.assertEqual(self.outbox.recover(), {"unknown": 1})
        self.assertEqual(self.outbox.recover(), {"unknown": 0})
        self.assertIsNone(self.outbox.claim("notion:test"))
        with self.assertRaises(ResearchError):
            self.finish(item, "SUCCEEDED", external_id="page-1")
        self.outbox.resolve(item["event_id"], "FAILED", "sender stopped; confirmed not sent")
        self.outbox.retry(item["event_id"])
        new_item = self.outbox.claim("notion:test")
        self.assertNotEqual(item["attempt_token"], new_item["attempt_token"])
        with self.assertRaises(ResearchError):
            self.finish(item, "FAILED")
        self.finish(new_item, "SUCCEEDED", external_id="page-1")

    def test_slack_receipts_remain_attached_to_each_revision(self):
        self.enqueue("slack:test")
        self.finish(self.outbox.claim("slack:test"), "SUCCEEDED", external_id="message-1")
        self.revision()
        self.enqueue("slack:test")
        self.finish(self.outbox.claim("slack:test"), "SUCCEEDED", external_id="message-2")
        self.assertEqual(
            [row["external_id"] for row in self.outbox.list()], ["message-1", "message-2"]
        )

    def test_claim_itself_recovers_expired_attempt(self):
        self.enqueue()
        self.outbox.claim("notion:test", lease_seconds=0)
        self.assertIsNone(self.outbox.claim("notion:test"))
        self.assertEqual(self.outbox.list()[0]["status"], "UNKNOWN")

    def test_pending_old_revision_is_superseded_even_without_new_enqueue(self):
        self.enqueue()
        self.revision()
        self.assertIsNone(self.outbox.claim("notion:test"))
        self.assertEqual(self.outbox.list()[0]["status"], "SUPERSEDED")
        self.enqueue()
        self.assertEqual(self.outbox.claim("notion:test")["revision"], 2)

    def test_enqueue_supersedes_failed_revision_and_retry_never_resends_it(self):
        self.enqueue()
        item = self.outbox.claim("notion:test")
        self.finish(item, "FAILED")
        self.revision()
        self.assertEqual(self.outbox.retry(item["event_id"])["status"], "SUPERSEDED")
        self.enqueue()
        self.assertEqual(self.outbox.claim("notion:test")["revision"], 2)

    def test_new_revision_waits_for_active_delivery(self):
        self.enqueue()
        first = self.outbox.claim("notion:test")
        self.revision()
        self.enqueue()
        self.assertIsNone(self.outbox.claim("notion:test"))
        self.finish(first, "SUCCEEDED", external_id="page-1")
        self.assertEqual(self.outbox.claim("notion:test")["revision"], 2)

    def test_retry_respects_not_before_time(self):
        self.enqueue()
        item = self.outbox.claim("notion:test")
        self.finish(item, "FAILED", retry_after=3600)
        self.outbox.retry(item["event_id"])
        self.assertIsNone(self.outbox.claim("notion:test"))
        with self.store.connection() as db:
            db.execute("UPDATE outbox SET available_at='2000-01-01T00:00:00+00:00'")
            db.commit()
        self.assertIsNotNone(self.outbox.claim("notion:test"))

    def test_invalid_targets_and_missing_import_are_rejected(self):
        for target in ["https://example.test", "slack:", "notion:has spaces"]:
            with self.assertRaises(ResearchError):
                self.enqueue(target)
        with self.assertRaises(ResearchError):
            self.outbox.enqueue("missing", "missing", "notion:test")
        self.assertEqual(self.outbox.list(), [])

    def test_evidence_tampering_blocks_enqueue_and_claim(self):
        self.enqueue()
        (Path(self.record["artifact_path"]) / "report.md").write_text("tampered")
        with self.assertRaises(ResearchError):
            self.enqueue("slack:test")
        with self.assertRaises(ResearchError):
            self.outbox.claim("notion:test")
        self.assertEqual(self.outbox.list()[0]["attempts"], 0)

    def test_success_requires_receipt_and_reconciliation_requires_evidence(self):
        self.enqueue()
        item = self.outbox.claim("notion:test")
        with self.assertRaises(ResearchError):
            self.finish(item, "SUCCEEDED")
        self.finish(item, "UNKNOWN")
        with self.assertRaises(ResearchError):
            self.outbox.resolve(item["event_id"], "FAILED", " ")
        resolved = self.outbox.resolve(item["event_id"], "FAILED", "sender stopped; no delivery")
        self.assertIn("UNKNOWN", resolved["history"][0]["detail"])

    def test_backup_keeps_receipts_and_quarantines_all_unfinished_deliveries(self):
        self.enqueue()
        self.finish(self.outbox.claim("notion:test"), "SUCCEEDED", external_id="page-1")
        pending = self.enqueue("slack:pending")
        self.enqueue("slack:active")
        self.outbox.claim("slack:active")
        self.enqueue("slack:failed")
        self.finish(self.outbox.claim("slack:failed"), "FAILED")
        self.enqueue("slack:unknown")
        self.finish(self.outbox.claim("slack:unknown"), "UNKNOWN")
        create_backup(self.store, self.root / "backup")
        restored = Store(self.root / "restored")
        restore_backup(self.root / "backup", restored.root)
        ledger = Outbox(restored)
        rows = {r["destination"]: r for r in ledger.list()}
        self.assertEqual(rows["notion:test"]["status"], "SUCCEEDED")
        self.assertEqual(rows["notion:test"]["external_id"], "page-1")
        for destination in ["slack:pending", "slack:active", "slack:failed", "slack:unknown"]:
            self.assertEqual(rows[destination]["status"], "UNKNOWN")
            self.assertIsNone(ledger.claim(destination))
        ledger.resolve(pending["event_id"], "FAILED", "original sender stopped; not sent")
        ledger.retry(pending["event_id"])
        self.assertIsNotNone(ledger.claim("slack:pending"))
        restored.verify(restored.records()[0])

    def test_old_database_is_upgraded_without_changing_imports(self):
        with sqlite3.connect(self.store.root / "state.sqlite3") as db:
            db.executescript(
                "DROP TABLE delivery_attempts; DROP TABLE outbox; DROP TABLE external_objects;"
            )
        self.enqueue()
        self.assertEqual(self.store.records(), [self.record])

    def test_cli_enqueue_status_and_list(self):
        for args in [
            ["outbox", "enqueue", "synthetic-demo", "DEMO-001", "--destination", "notion:test"],
            ["outbox", "list"],
            ["status"],
        ]:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--state-dir", str(self.store.root), *args]), 0)
            self.assertIn("PENDING", output.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(
                    [
                        "--state-dir",
                        str(self.store.root),
                        "outbox",
                        "retry",
                        self.enqueue()["event_id"],
                    ]
                ),
                1,
            )
