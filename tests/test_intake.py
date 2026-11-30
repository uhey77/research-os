"""Intake CLI validation, response loss and cancellation semantics."""

import contextlib
import email.message
import io
import json
import unittest
import urllib.error
from datetime import datetime
from unittest.mock import patch

import test_cloud_bridge
from research_os.controllers.cli import main
from research_os.controllers.container import build_container
from research_os.domain.models import task_refs
from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.spec import night_window
from research_os.domain.models.validation import canonical
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.git import task_repository
from research_os.usecase.nightly import intake


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.base = test_cloud_bridge.BridgeTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.ref = task_refs.reference(self.base.fixture.spec)
        self.path = self.base.fixture.root / "reference.json"
        self.path.write_text(canonical(self.ref))
        self.calls = []
        self.state = "PENDING"
        self.cancelled = False
        self.drop = False

    def request(self, path, payload=None):
        self.calls.append((path, payload))
        if path.endswith("/cancel"):
            if self.state not in {"COMPLETED", "FAILED"}:
                self.cancelled = True
            if self.state in {"PENDING", "CLAIMED", "HELD"}:
                self.state = "CANCELLED"
        if self.drop and payload is not None:
            raise ResearchError("通信失敗")
        return {"job": {"spec": self.ref, "status": self.state, "cancel_requested": self.cancelled}}

    def manage(self, action, **kwargs):
        return (
            build_container(self.base.store)
            .get(intake.ManageCloudJob)
            .execute(
                action,
                self.base.config,
                client=self,
                reference_path=self.path,
                job_id=self.ref["job_id"],
                **kwargs,
            )
        )

    def test_registration_replay_sends_only_reference(self):
        self.assertEqual(self.manage("register")["status"], "ACK")
        self.assertEqual(self.manage("register")["status"], "ACK")
        self.assertEqual(self.calls, [("jobs", self.ref)] * 2)
        self.assertFalse(task_refs.TEXT_FIELDS & self.calls[0][1].keys())

    def test_invalid_commit_and_inline_body_never_send(self):
        for change in ({"code_commit": "0" * 40}, {"objective": "private"}):
            self.path.write_text(canonical({**self.ref, **change}))
            with self.assertRaises(ResearchError):
                self.manage("register")
        self.assertEqual(self.calls, [])

    def test_lost_response_retry_keeps_identical_request(self):
        self.drop = True
        with self.assertRaisesRegex(ResearchError, "同じ操作"):
            self.manage("register")
        self.drop = False
        self.assertEqual(self.manage("register")["status"], "ACK")
        self.assertEqual(self.calls[0], self.calls[1])

    def test_revise_route(self):
        self.manage("revise")
        self.assertEqual(self.calls, [("jobs/" + self.ref["job_id"] + "/revise", self.ref)])

    def test_cancel_states_and_replay(self):
        for state, effect in [
            ("PENDING", "CANCELLED"),
            ("CLAIMED", "CANCELLED"),
            ("HELD", "CANCELLED"),
            ("RUNNING", "STOP_REQUESTED"),
            ("REPORT_PENDING", "STOP_REQUESTED"),
            ("UNKNOWN", "STOP_REQUESTED"),
            ("COMPLETED", "ALREADY_TERMINAL"),
            ("FAILED", "ALREADY_TERMINAL"),
        ]:
            with self.subTest(state=state):
                self.state, self.cancelled = state, False
                self.assertEqual(self.manage("cancel")["cancel_effect"], effect)
                self.assertEqual(self.manage("cancel")["cancel_effect"], effect)

    def test_show_and_cancel_do_not_require_old_commit_locally(self):
        self.ref["code_commit"] = "0" * 40
        self.assertEqual(self.manage("show")["remote_status"], "PENDING")
        self.assertEqual(self.manage("cancel")["cancel_effect"], "CANCELLED")

    def test_other_project_cannot_be_cancelled(self):
        self.ref["project_id"] = "other"
        with self.assertRaises(ResearchError):
            self.manage("cancel")
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.calls[0][1])

    def test_wrong_ack_is_not_success(self):
        self.ref = {**self.ref, "task_revision": 2}
        with self.assertRaisesRegex(ResearchError, "異なるTask"):
            self.manage("register")

    def test_cli_uses_only_intake_token(self):
        with patch.dict(
            "os.environ", {"RESEARCH_OS_INTAKE_TOKEN": "i" * 40, "RESEARCH_OS_MAC_TOKEN": "m" * 40}
        ):
            with patch(
                "research_os.infrastructures.cloudflare.cloudflare_client.Client", return_value=self
            ) as client:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = main(
                        [
                            "--state-dir",
                            str(self.base.store.root),
                            "nightly",
                            "cloud-register",
                            str(self.path),
                            "--config",
                            str(self.base.config),
                        ]
                    )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "ACK")
        self.assertEqual(client.call_args.args[1], "i" * 40)
        self.assertNotIn("i" * 40, output.getvalue())

    def test_mac_token_is_not_fallback(self):
        with patch.dict("os.environ", {"RESEARCH_OS_MAC_TOKEN": "m" * 40}, clear=True):
            with self.assertRaisesRegex(ResearchError, "RESEARCH_OS_INTAKE_TOKEN"):
                build_container(self.base.store).get(intake.ManageCloudJob).execute(
                    "register", self.base.config, reference_path=self.path
                )

    def test_malformed_state_is_rejected(self):
        self.state = []
        with self.assertRaisesRegex(ResearchError, "状態が不正"):
            self.manage("show")

    def test_http_error_does_not_echo_remote_secret(self):
        client = cloudflare_client.Client("https://example.invalid", "i" * 40)
        body = io.BytesIO(b"private remote error")
        error = urllib.error.HTTPError(
            "https://example.invalid", 409, "private", email.message.Message(), body
        )
        with patch.object(client.opener, "open", side_effect=error):
            with self.assertRaises(ResearchError) as caught:
                client.request("jobs", self.ref)
        self.assertEqual(str(caught.exception), "受付APIがHTTP 409を返しました")
        self.assertTrue(body.closed)

    def test_bad_identifier_never_sent(self):
        with self.assertRaises(ResearchError):
            build_container(self.base.store).get(intake.ManageCloudJob).execute(
                "cancel", self.base.config, job_id="../secret", client=self
            )
        self.assertEqual(self.calls, [])


class EnqueueTests(unittest.TestCase):
    """朝の登録：今夜の枠・commit固定・再送と訂正の判定。"""

    def setUp(self):
        self.base = test_cloud_bridge.BridgeTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.fixture = self.base.fixture
        self.project = self.fixture.spec["project_id"]
        self.task = self.fixture.spec["task_id"]
        self.remote = None
        self.calls = []
        self.morning = datetime(2099, 1, 1, 8, 30, tzinfo=JST)

    def request(self, path, payload=None):
        self.calls.append((path, payload))
        if payload is None:
            if self.remote is None:
                raise cloudflare_client.HTTPStatusError(404)
        elif not path.endswith("/cancel"):
            self.remote = payload
        return {"job": {"spec": self.remote, "status": "PENDING", "cancel_requested": False}}

    def enqueue(self, **kwargs):
        return (
            build_container(self.base.store)
            .get(intake.EnqueueCloudJob)
            .execute(
                self.base.config,
                self.project,
                self.task,
                commit=self.fixture.commit,
                current=self.morning,
                client=self,
                **kwargs,
            )
        )

    def test_night_window_is_next_start(self):
        start, end = night_window("01:00", "06:00", self.morning)
        self.assertEqual(start.isoformat(), "2099-01-02T01:00:00+09:00")
        self.assertEqual(end.isoformat(), "2099-01-02T06:00:00+09:00")
        early = self.morning.replace(hour=0, minute=30)
        self.assertEqual(night_window("01:00", "06:00", early)[0].day, 1)
        start, end = night_window("23:00", "05:00", self.morning)
        self.assertEqual((start.day, end.day), (1, 2))

    def test_register_then_replay(self):
        first = self.enqueue()
        self.assertEqual((first["status"], first["action"]), ("ACK", "register"))
        self.assertEqual(first["job_id"], f"{self.project}-20990102")
        self.assertEqual(self.calls[1][0], "jobs")
        self.assertFalse(task_refs.TEXT_FIELDS & self.calls[1][1].keys())
        self.assertEqual(self.enqueue()["action"], "register")
        self.assertEqual(self.calls[3], self.calls[1])

    def test_dry_run_sends_nothing(self):
        before = self.base.config.read_bytes()
        self.assertEqual(self.enqueue(dry_run=True)["status"], "DRY_RUN")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.base.config.read_bytes(), before)

    def test_new_commit_updates_allowlist_and_revision_required(self):
        self.enqueue()
        self.fixture.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "next",
        )
        self.fixture.commit = self.fixture.git("rev-parse", "HEAD").strip()
        with self.assertRaisesRegex(ResearchError, "task_revision"):
            self.enqueue()
        # 失敗時にも許可commitは検証済みの値にしか変わらない
        data = json.loads(self.base.config.read_text())
        self.assertEqual(len(data["projects"][self.project]["code_commit"]), 40)

    def test_other_task_on_same_night_is_rejected(self):
        self.enqueue()
        assert self.remote is not None
        self.remote = {
            **self.remote,
            "task_id": "other-task",
            "task_path": task_refs.task_path("other-task"),
        }
        with self.assertRaisesRegex(ResearchError, "別Task"):
            self.enqueue()

    def test_project_defaults_to_the_only_configured_project(self):
        plan = (
            build_container(self.base.store)
            .get(intake.EnqueueCloudJob)
            .execute(
                self.base.config,
                None,
                self.task,
                commit=self.fixture.commit,
                current=self.morning,
                client=self,
                dry_run=True,
            )
        )
        self.assertEqual(plan["job_id"], f"{self.project}-20990102")

    def test_project_required_when_several_are_configured(self):
        data = json.loads(self.base.config.read_text())
        data["projects"]["other-study"] = dict(data["projects"][self.project])
        self.base.config.write_text(json.dumps(data))
        with self.assertRaisesRegex(ResearchError, "--project-id"):
            build_container(self.base.store).get(intake.EnqueueCloudJob).execute(
                self.base.config, None, self.task, client=self
            )
        self.assertEqual(self.calls, [])

    def test_resolve_commit_from_local_ref(self):
        commit = task_repository.resolve_commit(self.fixture.repo, "HEAD", fetch=False)
        self.assertEqual(commit, self.fixture.commit)
        with self.assertRaises(ResearchError):
            task_repository.resolve_commit(self.fixture.repo, "no-such-ref", fetch=False)
