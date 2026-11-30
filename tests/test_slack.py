import io
import json
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

import test_outbox
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.net import NoRedirect
from research_os.infrastructures.slack.slack import configure, post
from research_os.infrastructures.sqlite.backup import create_backup
from research_os.usecase.delivery.send_to_slack import SendToSlack

URL = "https://hooks.slack.com/services/T123/B123/secret"


class SlackTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_outbox.OutboxTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        configure(self.store, "slack:test", "T123", "C123", URL)

    def test_once_and_no_invented_id(self):
        self.fixture.enqueue("slack:test")
        with patch(
            "research_os.infrastructures.slack.slack.post",
            return_value=("SUCCEEDED", "HTTP 200 / ok", 0),
        ) as send:
            self.assertEqual(
                build_container(self.store).get(SendToSlack).execute("slack:test")["status"],
                "SUCCEEDED",
            )
            self.assertFalse(
                build_container(self.store).get(SendToSlack).execute("slack:test")["sent"]
            )
            send.assert_called_once()
            self.assertNotIn(str(self.store.root), send.call_args.args[1].decode())
        item = self.fixture.outbox.list()[0]
        self.assertIsNone(item["external_id"])
        self.assertNotIn(URL, json.dumps(item))

    def test_unknown_never_retried(self):
        self.fixture.enqueue("slack:test")
        with patch(
            "research_os.infrastructures.slack.slack.post", return_value=("UNKNOWN", "timeout", 0)
        ) as send:
            self.assertEqual(
                build_container(self.store).get(SendToSlack).execute("slack:test")["status"],
                "UNKNOWN",
            )
            self.assertFalse(
                build_container(self.store).get(SendToSlack).execute("slack:test")["sent"]
            )
            send.assert_called_once()

    def test_destination_cannot_change(self):
        with self.assertRaises(ResearchError):
            configure(self.store, "slack:test", "T123", "C456", URL)
        with self.assertRaises(ResearchError):
            configure(self.store, "slack:test", "T123", "C123", URL + "other")

    def test_secret_not_in_backup(self):
        target = self.fixture.root / "backup"
        create_backup(self.store, target)
        self.assertFalse((target / "secrets").exists())
        for path in target.rglob("*"):
            if path.is_file():
                self.assertNotIn(URL.encode(), path.read_bytes())

    def test_http_outcomes_and_secret_sanitization(self):
        for code, outcome in [
            (400, "FAILED"),
            (403, "FAILED"),
            (429, "FAILED"),
            (500, "UNKNOWN"),
            (302, "UNKNOWN"),
        ]:
            headers = Message()
            headers["Retry-After"] = "120"
            error = urllib.error.HTTPError(URL, code, URL, headers, io.BytesIO())
            with patch("urllib.request.OpenerDirector.open", side_effect=error):
                result = post(URL, b"{}")
            self.assertEqual(result[0], outcome)
            self.assertNotIn(URL, str(result))
            if code == 429:
                self.assertEqual(result[2], 120)
        with patch("urllib.request.OpenerDirector.open", side_effect=OSError(URL)):
            self.assertEqual(post(URL, b"{}")[0], "UNKNOWN")

    def test_redirect_is_disabled(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, URL))

    def test_ack_rejects_wrong_service(self):
        self.fixture.enqueue()
        item = self.fixture.outbox.claim("notion:test")
        with self.assertRaises(ResearchError):
            self.fixture.outbox.acknowledge_webhook(item["event_id"], item["attempt_token"], "ok")
