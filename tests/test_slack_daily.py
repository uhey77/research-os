"""Slack Daily：受信の絞り込み、壁打ち、Task登録、朝の報告、Socket Mode通信。"""

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ledgers import NightlyJobs
from research_os import research
from research_os.controllers.container import build_container
from research_os.controllers.services.slack_daily_service import Service
from research_os.domain.models import settings
from research_os.domain.models.clock import JST
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job import branch as nightly_job_branch
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.validation import canonical
from research_os.domain.services.intake_api import IIntakeApi
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.codex import codex_process
from research_os.infrastructures.config.config_files import load_slack_daily_config
from research_os.infrastructures.files import AtomicFileWriter
from research_os.infrastructures.git import research_repo
from research_os.infrastructures.slack import slack_api, websocket
from research_os.infrastructures.slack.slack_api import SlackError, split_text
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.daily import slack_daily
from research_os.usecase.nightly.intake import EnqueueCloudJob, ManageCloudJob

CHANNEL, USER = "C0TEST", "U0OWNER"
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
TASK = {"objective": "目的", "rationale": "経緯", "acceptance_criteria": "完了条件"}


def git(repository, *args):
    return subprocess.check_output(
        ["git", "-C", str(repository), *args],
        stderr=subprocess.DEVNULL,
        env={**os.environ, **GIT_IDENTITY},
    ).decode()


class FakeSlack:
    def __init__(self):
        self.posts, self.updates, self.counter = [], [], 0

    def post(self, channel, text, *, thread_ts=None, blocks=None):
        self.counter += 1
        ts = f"2000000000.{self.counter:06d}"
        self.posts.append(
            {"channel": channel, "text": text, "thread_ts": thread_ts, "ts": ts, "blocks": blocks}
        )
        return ts

    def update(self, channel, ts, text, *, blocks=None):
        self.updates.append({"ts": ts, "text": text, "blocks": blocks})

    def upload(self, channel, path, *, thread_ts=None, title=None, comment=None):
        self.uploads = getattr(self, "uploads", [])
        self.uploads.append({"path": path, "thread_ts": thread_ts, "title": title})


class ScriptedProcess:
    """poll() が決めた順に値を返すプロセスの偽物。"""

    returncode, pid = 0, 0

    def __init__(self, polls):
        self.polls = iter(polls)

    def poll(self):
        return next(self.polls)


class SilentSocket:
    def send_text(self, text):
        pass


class AcceptingDaily:
    """受け取ったイベントを記録して、すべて受け付ける Daily の偽物。"""

    config = SimpleNamespace(channel_id=CHANNEL)

    def __init__(self, accepted):
        self.accepted = accepted

    def accept(self, event):
        self.accepted.append(event)
        return True


class LinkApp:
    def socket_url(self):
        return "wss://example.invalid/link"


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=None):
        return self.body


class UploadOpener:
    """Slackのファイルアップロードの3段階に応答し、送られたリクエストを記録する。"""

    def __init__(self, requests):
        self.requests = requests

    def open(self, request, timeout=None):
        self.requests.append(request)
        if request.full_url.endswith("getUploadURLExternal"):
            return FakeResponse(
                b'{"ok":true,"upload_url":"https://files.slack.com/upload/v1/x","file_id":"F1"}'
            )
        return FakeResponse(b'{"ok":true}' if "slack.com/api" in request.full_url else b"")


class StatusSlack(FakeSlack):
    """「考え中」表示に対応したSlack。errorを指定するとそのエラーコードで失敗する。"""

    def __init__(self, error=None):
        super().__init__()
        self.statuses, self.error = [], error

    def set_status(self, channel, thread_ts, status, loading_messages=None):
        if self.error:
            raise SlackError(
                f"Slack API assistant.threads.setStatus: {self.error}", code=self.error
            )
        # 実際のSlackは途中経過1件が50文字を超えるとinvalid_argumentsで拒否する。
        if any(len(m) > 50 for m in loading_messages or []):
            raise SlackError("setStatus: invalid_arguments", code="invalid_arguments")
        self.statuses.append((thread_ts, status, loading_messages))


class FakeIntake:
    """受付APIの代わり。今夜の枠の登録・訂正・取消だけを再現する。"""

    def __init__(self, fail_writes=False):
        self.remote: dict = {}
        self.status, self.cancelled, self.calls = "PENDING", False, []
        self.fail_writes = fail_writes

    def request(self, path, payload=None):
        self.calls.append((path, payload))
        if self.fail_writes and payload is not None:
            raise ResearchError("通信失敗")
        if path.endswith("/cancel"):
            self.cancelled, self.status = True, "CANCELLED"
        elif payload is not None:
            self.remote = payload
        elif not self.remote:
            raise cloudflare_client.HTTPStatusError(404)
        return {
            "job": {"spec": self.remote, "status": self.status, "cancel_requested": self.cancelled}
        }


class SlackDailyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        patcher = patch.dict(os.environ, GIT_IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.origin = self.root / "origin.git"
        subprocess.check_call(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)])
        self.repo = self.root / "research repo"
        subprocess.check_call(
            ["git", "clone", "-q", str(self.origin), str(self.repo)], stderr=subprocess.DEVNULL
        )
        tasks = self.repo / "research" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "task-001.json").write_text(
            canonical(
                {
                    "schema_version": 1,
                    "project_id": "synthetic",
                    "task_id": "task-001",
                    "task_revision": 1,
                    **TASK,
                }
            )
        )
        (self.repo / "dirty.txt").write_text("本人の作業\n")
        git(self.repo, "add", "research")
        git(self.repo, "commit", "-qm", "init")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        self.bridge = self.root / "bridge.json"
        self.bridge.write_text(
            json.dumps(
                {
                    "base_url": "https://intake.example.invalid",
                    "mac_id": "test-mac",
                    "projects": {
                        "synthetic": {"repository": str(self.repo), "code_commit": self.head}
                    },
                }
            )
        )
        self.config = {
            "team_id": "T0TEST",
            "channel_id": CHANNEL,
            "user_id": USER,
            "project_id": "synthetic",
            "morning_time": "08:00",
            "night_start": "01:00",
            "night_deadline": "06:00",
        }
        self.store = Store(self.root / "state")
        self.slack = FakeSlack()
        self.intake = FakeIntake()
        self.now = datetime(2099, 1, 1, 9, 0, tzinfo=JST)
        self.replies: list[dict] = []
        self.prompts = []
        self.daily = slack_daily.Daily(
            self.store,
            settings.DailySettings.model_validate(self.config),
            self.bridge,
            self.slack,
            jobs=build_container(self.store).get(INightlyJobQueryRepository),
            files=AtomicFileWriter(),
            intake_api=build_container(self.store).get(IIntakeApi),
            enqueue=build_container(self.store).get(EnqueueCloudJob),
            manage=build_container(self.store).get(ManageCloudJob),
            intake_client=self.intake,
            chat=self.chat,
            clock=lambda: self.now,
        )

    def chat(self, prompt, thread):
        self.prompts.append(prompt)
        return self.replies.pop(0)

    def message(self, text, ts, thread=None, **extra):
        event = {"type": "message", "channel": CHANNEL, "user": USER, "text": text, "ts": ts}
        if thread:
            event["thread_ts"] = thread
        return {**event, **extra}

    def run_inbox(self):
        for row in self.daily.pending():
            self.daily.process(row)

    def test_prompt_lists_the_study_references(self):
        # 研究固有の定義がないprojectは既定の資料を示す。
        prompt = self.daily.prompt("1.1")
        self.assertIn("主な資料: " + ", ".join(research.DEFAULT_DAILY_REFERENCES), prompt)
        self.assertNotIn("resarch_plan.md", prompt)

    # ---- 受信 ---------------------------------------------------------------

    def test_accepts_only_owner_plain_messages_once(self):
        ignored = [
            self.message("x", "1.1", user="U0OTHER"),
            self.message("x", "1.2", channel="C0OTHER"),
            self.message("x", "1.3", bot_id="B1"),
            self.message("x", "1.4", subtype="message_changed"),
            self.message("   ", "1.5"),
            {"type": "reaction_added", "user": USER},
            None,
        ]
        for event in ignored:
            self.assertFalse(self.daily.accept(event))
        self.assertTrue(self.daily.accept(self.message("相談", "1.6")))
        self.assertFalse(self.daily.accept(self.message("相談", "1.6")))
        self.assertEqual([r["ts"] for r in self.daily.pending()], ["1.6"])

    def test_commands_need_exact_phrases(self):
        self.assertTrue(slack_daily.is_command(slack_daily.REGISTER, "登録"))
        self.assertTrue(slack_daily.is_command(slack_daily.REGISTER, " 登録してください。"))
        self.assertFalse(slack_daily.is_command(slack_daily.REGISTER, "登録の前に相談したい"))
        self.assertTrue(slack_daily.is_command(slack_daily.CANCEL, "取消"))
        self.assertFalse(slack_daily.is_command(slack_daily.CANCEL, "取消すべきか迷う"))

    # ---- 壁打ち -------------------------------------------------------------

    def test_conversation_keeps_thread_history_and_proposal(self):
        self.replies = [
            {"reply": "論点は2つです", "task": None},
            {"reply": "Task案をまとめました", "task": TASK},
        ]
        self.daily.accept(self.message("次は何をやるべき？", "1.1"))
        self.run_inbox()
        self.daily.accept(self.message("案にして", "1.2", thread="1.1"))
        self.run_inbox()
        # 2回目の問い合わせには、1回目の本人発言とBotの応答が含まれる。
        self.assertIn("次は何をやるべき？", self.prompts[1])
        self.assertIn("論点は2つです", self.prompts[1])
        self.assertEqual(self.slack.updates[0]["text"], f"<@{USER}> 論点は2つです")
        self.assertIn("「登録」と返信", self.slack.posts[-1]["text"])
        self.assertTrue(all(p["thread_ts"] == "1.1" for p in self.slack.posts))

    def test_failure_is_reported_in_thread_and_next_message_continues(self):
        self.replies = [{"reply": "ok", "task": None}]

        def broken(prompt, thread):
            raise ResearchError("Codexの応答に失敗しました")

        self.daily.chat = broken
        self.daily.accept(self.message("質問", "1.1"))
        self.run_inbox()
        self.assertIn("処理できませんでした", self.slack.posts[-1]["text"])
        self.daily.chat = self.chat
        self.daily.accept(self.message("もう一度", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertEqual(self.slack.updates[-1]["text"], f"<@{USER}> ok")

    def test_thinking_status_replaces_placeholder(self):
        self.daily.slack = self.slack = StatusSlack()
        self.replies = [{"reply": "答えです", "task": None}]
        self.daily.accept(self.message("質問", "1.1"))
        self.run_inbox()
        self.assertEqual(self.slack.statuses[0][:2], ("1.1", slack_daily.THINKING))
        self.assertEqual([p["text"] for p in self.slack.posts], [f"<@{USER}> 答えです"])
        self.assertEqual(self.slack.updates, [])

    def test_replies_are_rendered_as_markdown_blocks(self):
        self.daily.slack = self.slack = StatusSlack()
        self.replies = [{"reply": "**現在地**\n\n- 一つ目\n- 二つ目", "task": None}]
        self.daily.accept(self.message("質問", "1.1"))
        self.run_inbox()
        # 本文は標準のMarkdownのままmarkdownブロックで送り、メンションは別のsectionに置く。
        self.assertEqual(
            self.slack.posts[0]["blocks"],
            [
                {"type": "section", "text": {"type": "mrkdwn", "text": f"<@{USER}>"}},
                {"type": "markdown", "text": "**現在地**\n\n- 一つ目\n- 二つ目"},
            ],
        )
        self.assertIn("箇条書きは行頭の`- `", self.daily.prompt("1.1"))

    def test_mentions_owner_once_per_response(self):
        self.daily.slack = self.slack = StatusSlack()
        self.replies = [{"reply": "a" * 3500 + "\n" + "b", "task": TASK}]
        self.daily.accept(self.message("案にして", "1.1"))
        self.run_inbox()
        texts = [p["text"] for p in self.slack.posts]
        # 分割された応答とTask案を合わせても、メンションは最初の1件だけ。
        self.assertEqual(len(texts), 3)
        self.assertTrue(texts[0].startswith(f"<@{USER}> "))
        self.assertEqual(sum(f"<@{USER}>" in t for t in texts), 1)
        # 会話履歴（次のCodexへの入力）にはメンションを残さない。
        history = self.daily.history("1.1")
        self.assertFalse(any("<@" in m["text"] for m in history))
        self.daily.accept(self.message("取消", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertTrue(self.slack.posts[-1]["text"].startswith(f"<@{USER}> "))

    def test_unsupported_status_falls_back_to_placeholder_once(self):
        self.daily.slack = self.slack = StatusSlack(error="missing_scope")
        self.replies = [{"reply": "一回目", "task": None}, {"reply": "二回目", "task": None}]
        for ts in ("1.1", "1.2"):
            self.daily.accept(self.message("質問", ts, thread="1.1"))
            self.run_inbox()
        self.assertFalse(self.daily.status_supported)
        self.assertEqual(
            [u["text"] for u in self.slack.updates], [f"<@{USER}> 一回目", f"<@{USER}> 二回目"]
        )
        self.assertEqual([p["text"] for p in self.slack.posts].count("考えています…"), 2)

    def test_transient_status_error_keeps_status(self):
        self.daily.slack = self.slack = StatusSlack(error="invalid_arguments")
        self.assertFalse(self.daily.thinking("1.1", ["x"]))
        self.assertTrue(self.daily.status_supported)

    def test_top_level_message_does_not_disable_status(self):
        # チャンネル直下の投稿（返信のない親投稿）ではSlackがinvalid_thread_tsを返す。
        self.daily.slack = self.slack = StatusSlack(error="invalid_thread_ts")
        self.replies = [{"reply": "答え", "task": None}]
        self.daily.accept(self.message("質問", "2.1"))
        self.run_inbox()
        self.assertEqual([p["text"] for p in self.slack.posts].count("考えています…"), 1)
        self.assertTrue(self.daily.status_supported)

    def test_long_progress_fits_status_limit(self):
        self.daily.slack = self.slack = StatusSlack()
        self.assertTrue(self.daily.thinking("1.1", ["読んでいます：" + "a" * 100]))
        self.assertEqual(len(self.slack.statuses[0][2][0]), slack_daily.LOADING_LIMIT)

    def test_progress_is_shown_while_codex_runs(self):
        self.daily.slack = self.slack = StatusSlack()
        events = self.root / "events.jsonl"
        lines = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "計画を読みます"}},
            {
                "type": "item.started",
                "item": {
                    "type": "command_execution",
                    "command": "/bin/zsh -c 'cat a/plan.md b.py'",
                },
            },
            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"reply":"x"}'}},
        ]
        events.write_text("".join(json.dumps(line) + "\n" for line in lines))

        with patch("research_os.usecase.daily.slack_daily.time.sleep"):
            self.daily.follow(ScriptedProcess([None, None, 0]), events, "1.1")
        shown = self.slack.statuses[-1][2]
        self.assertEqual(shown, ["計画を読みます", "読んでいます：plan.md、b.py"])

    def test_reply_schema_is_validated(self):
        path = self.root / "reply.json"
        for bad in (
            {"reply": "", "task": None},
            {"reply": "x"},
            {"reply": "x", "task": {"objective": "a"}},
        ):
            path.write_text(json.dumps(bad))
            with self.assertRaises(ResearchError):
                slack_daily.read_reply(path)
        path.write_text(json.dumps({"reply": "x", "task": TASK}))
        self.assertEqual(slack_daily.read_reply(path)["task"], TASK)

    # ---- 登録 ---------------------------------------------------------------

    def propose(self, thread="1.1"):
        self.replies.append({"reply": "案です", "task": TASK})
        self.daily.accept(self.message("案にして", thread))
        self.run_inbox()

    def test_register_requires_proposal(self):
        self.daily.accept(self.message("登録", "1.1"))
        self.run_inbox()
        self.assertIn("Task案がまだありません", self.slack.posts[-1]["text"])
        self.assertEqual(self.intake.calls, [])

    def test_register_pushes_next_task_and_enqueues_tonight(self):
        self.propose()
        (self.repo / "dirty.txt").write_text("未保存の作業\n")
        self.daily.accept(self.message("登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertIn("今夜の枠に登録しました", self.slack.posts[-1]["text"])
        # originのmainにtask-002が1commitで追加され、手元のmainもそこへ早送りされる。
        # untrackedの本人の作業はそのまま残る。
        remote = git(self.origin, "rev-parse", "main").strip()
        self.assertEqual(git(self.origin, "rev-parse", "main~1").strip(), self.head)
        body = json.loads(git(self.origin, "show", "main:research/tasks/task-002.json"))
        self.assertEqual((body["task_id"], body["task_revision"]), ("task-002", 1))
        self.assertEqual(body["objective"], TASK["objective"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), remote)
        self.assertTrue((self.repo / "research/tasks/task-002.json").exists())
        self.assertEqual((self.repo / "dirty.txt").read_text(), "未保存の作業\n")
        self.assertIn("手元の研究リポジトリのmainも", self.slack.posts[-1]["text"])
        self.assertEqual(self.intake.remote["task_id"], "task-002")
        self.assertEqual(self.intake.remote["code_commit"], remote)
        self.assertEqual(self.intake.remote["not_before"], "2099-01-02T01:00:00.000+09:00")
        self.assertNotIn("objective", self.intake.remote)
        # 再度「登録」しても二重にpushしない。
        self.daily.accept(self.message("登録", "1.3", thread="1.1"))
        self.run_inbox()
        self.assertIn("登録済み", self.slack.posts[-1]["text"])
        self.assertEqual(git(self.origin, "rev-parse", "main").strip(), remote)

    def record_pull(self, state):
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO slack_pull_requests VALUES (?,?,?,?,?)",
                ("synthetic-20990101", "research-os/x", "c" * 40, "https://g/pull/1", "t"),
            )
            db.commit()
        self.states = {"https://g/pull/1": state}
        self.merged = []
        self.daily.pr_state = lambda repository, url: self.states[url]

        def merge(repository, url):
            self.merged.append(url)
            self.states[url] = "MERGED"

        self.daily.merge_pr = merge

    def test_unmerged_pull_request_holds_registration(self):
        self.record_pull("OPEN")
        self.propose()
        self.daily.accept(self.message("登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertIn("まだマージされていません", self.slack.posts[-1]["text"])
        self.assertEqual(git(self.origin, "rev-parse", "main").strip(), self.head)
        self.assertEqual(self.intake.calls, [])
        # 「マージ」してから「登録」すると、そのまま登録できる。
        self.daily.accept(self.message("マージ", "1.3", thread="1.1"))
        self.run_inbox()
        self.assertEqual(self.merged, ["https://g/pull/1"])
        self.assertIn("マージしました", self.slack.posts[-1]["text"])
        self.daily.accept(self.message("登録", "1.4", thread="1.1"))
        self.run_inbox()
        self.assertIn("今夜の枠に登録しました", self.slack.posts[-1]["text"])
        # マージ済みなら再度マージしない。
        self.daily.accept(self.message("PRをマージして", "1.5", thread="1.1"))
        self.run_inbox()
        self.assertIn("マージ済み", self.slack.posts[-1]["text"])
        self.assertEqual(self.merged, ["https://g/pull/1"])

    def test_register_without_merging_on_request(self):
        self.record_pull("OPEN")
        self.propose()
        self.daily.accept(self.message("このまま登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertIn("今夜の枠に登録しました", self.slack.posts[-1]["text"])
        self.assertEqual(self.merged, [])

    def test_merge_without_pull_request(self):
        self.daily.accept(self.message("マージ", "1.1"))
        self.run_inbox()
        self.assertIn("マージできるPRがありません", self.slack.posts[-1]["text"])

    def test_chat_knows_last_night_pull_request(self):
        self.add_job("COMPLETED")
        self.record_pull("OPEN")
        self.replies = [{"reply": "了解", "task": None}]
        self.daily.accept(self.message("昨夜のはどう？", "1.1"))
        self.run_inbox()
        self.assertIn("https://g/pull/1", self.prompts[0])
        self.assertIn('"state":"OPEN"', self.prompts[0])

    # ---- 手元のmainの同期 -------------------------------------------------------

    def merge_on_github(self, name="merged.txt"):
        """別のcloneからoriginのmainへpushし、GitHub上でのマージを再現する。"""
        other = self.root / ("other-" + name)
        if not other.exists():
            subprocess.check_call(
                ["git", "clone", "-q", str(self.origin), str(other)], stderr=subprocess.DEVNULL
            )
        git(other, "pull", "-q", "origin", "main")
        (other / name).write_text("マージされた変更\n")
        git(other, "add", name)
        git(other, "commit", "-qm", "merge " + name)
        git(other, "push", "-q", "origin", "HEAD:main")
        return git(other, "rev-parse", "HEAD").strip()

    def test_chat_sees_github_merge_and_updates_local_main(self):
        merged = self.merge_on_github()
        self.replies = [{"reply": "反映されています", "task": None}]
        self.daily.accept(self.message("マージしたよ", "1.1"))
        self.run_inbox()
        # 壁打ちの前に手元のmainを早送りし、その状態をCodexへ渡す。
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), merged)
        self.assertTrue((self.repo / "merged.txt").exists())
        self.assertIn('"state":"updated"', self.prompts[0])
        self.assertIn(merged, self.prompts[0])
        self.assertIn('"repository_head":"main"', self.prompts[0])

    def test_merge_reports_local_main(self):
        self.record_pull("OPEN")

        def merge(repository, url):
            self.merge_on_github()
            self.states[url] = "MERGED"

        self.daily.merge_pr = merge
        self.daily.accept(self.message("マージ", "1.1"))
        self.run_inbox()
        text = self.slack.posts[-1]["text"]
        self.assertIn("マージしました", text)
        self.assertIn("手元の研究リポジトリのmainも", text)
        self.assertTrue((self.repo / "merged.txt").exists())

    def test_sync_moves_only_the_ref_when_main_is_not_checked_out(self):
        git(self.repo, "switch", "-q", "-c", "feature")
        merged = self.merge_on_github()
        result = research_repo.sync_local_main(self.repo)
        self.assertEqual(result["state"], "updated")
        self.assertEqual(result["repository_head"], "feature")
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), merged)
        # 作業ツリー（featureブランチ）には触れない。
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), self.head)
        self.assertFalse((self.repo / "merged.txt").exists())

    def test_sync_updates_main_checked_out_in_linked_worktree(self):
        git(self.repo, "switch", "-q", "-c", "feature")
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", str(linked), "main")
        merged = self.merge_on_github()
        self.assertEqual(research_repo.sync_local_main(self.repo)["state"], "updated")
        self.assertEqual(git(linked, "rev-parse", "HEAD").strip(), merged)
        self.assertTrue((linked / "merged.txt").exists())
        self.assertEqual(git(linked, "status", "--porcelain"), "")

    def test_sync_keeps_uncommitted_tracked_changes(self):
        path = self.repo / "research/tasks/task-001.json"
        path.write_text("編集中\n")
        self.merge_on_github()
        result = research_repo.sync_local_main(self.repo)
        self.assertEqual(result["state"], "skipped")
        self.assertIn("未commitの変更", result["detail"])
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), self.head)
        self.assertEqual(path.read_text(), "編集中\n")
        self.assertIn("git pull", slack_daily.local_note(result))

    def test_sync_keeps_local_commits(self):
        (self.repo / "local.txt").write_text("手元だけ\n")
        git(self.repo, "add", "local.txt")
        git(self.repo, "commit", "-qm", "local")
        local = git(self.repo, "rev-parse", "HEAD").strip()
        self.merge_on_github()
        result = research_repo.sync_local_main(self.repo)
        self.assertEqual(result["state"], "skipped")
        self.assertIn("にないcommit", result["detail"])
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), local)

    def test_sync_refuses_to_overwrite_untracked_file(self):
        (self.repo / "merged.txt").write_text("本人のuntracked\n")
        self.merge_on_github()
        result = research_repo.sync_local_main(self.repo)
        self.assertEqual(result["state"], "skipped")
        self.assertEqual((self.repo / "merged.txt").read_text(), "本人のuntracked\n")
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), self.head)

    def test_periodic_refresh_waits_for_interval(self):
        self.assertEqual(self.daily.refresh_local()["state"], "current")
        merged = self.merge_on_github()
        # 間隔内は取得しない。
        self.assertIsNone(self.daily.refresh_local())
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), self.head)
        self.daily.synced_at = time.monotonic() - slack_daily.SYNC_INTERVAL - 1
        self.assertEqual(self.daily.refresh_local()["state"], "updated")
        self.assertEqual(git(self.repo, "rev-parse", "main").strip(), merged)

    def test_sync_failure_does_not_stop_chat(self):
        git(self.repo, "remote", "set-url", "origin", str(self.root / "missing.git"))
        self.replies = [{"reply": "了解", "task": None}]
        self.daily.accept(self.message("どう？", "1.1"))
        self.run_inbox()
        self.assertEqual(self.slack.updates[-1]["text"], f"<@{USER}> 了解")
        self.assertIn('"state":"failed"', self.prompts[0])

    def test_second_registration_same_night_revises_task(self):
        self.propose()
        self.daily.accept(self.message("登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.propose(thread="2.1")
        self.daily.accept(self.message("登録", "2.2", thread="2.1"))
        self.run_inbox()
        self.assertIn("訂正しました", self.slack.posts[-1]["text"])
        body = json.loads(git(self.origin, "show", "main:research/tasks/task-002.json"))
        self.assertEqual(body["task_revision"], 2)
        self.assertFalse(
            git(self.origin, "ls-tree", "--name-only", "main", "research/tasks/")
            .splitlines()
            .count("research/tasks/task-003.json")
        )

    def test_cancelled_night_refuses_new_task(self):
        self.propose()
        self.daily.accept(self.message("登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.daily.accept(self.message("取消", "1.3", thread="1.1"))
        self.run_inbox()
        self.assertIn("取り消しました", self.slack.posts[-1]["text"])
        before = git(self.origin, "rev-parse", "main").strip()
        self.propose(thread="2.1")
        self.daily.accept(self.message("登録", "2.2", thread="2.1"))
        self.run_inbox()
        self.assertIn("新しいTaskを登録できません", self.slack.posts[-1]["text"])
        self.assertEqual(git(self.origin, "rev-parse", "main").strip(), before)

    def test_push_resumes_without_duplicate_commit(self):
        self.propose()
        self.intake.fail_writes = True
        self.daily.accept(self.message("登録", "1.2", thread="1.1"))
        self.run_inbox()
        self.assertIn("処理できませんでした", self.slack.posts[-1]["text"])
        pushed = git(self.origin, "rev-parse", "main").strip()
        self.intake = FakeIntake()
        self.daily.intake_client = self.intake
        self.daily.accept(self.message("登録", "1.3", thread="1.1"))
        self.run_inbox()
        self.assertIn("登録しました", self.slack.posts[-1]["text"])
        self.assertEqual(git(self.origin, "rev-parse", "main").strip(), pushed)

    # ---- 朝の報告 -----------------------------------------------------------

    def add_job(self, status, **extra):
        spec = {
            "schema_version": 1,
            "job_id": "synthetic-20990101",
            "project_id": "synthetic",
            "scheduled_date": "2099-01-01",
            "kind": "nightly",
            "task_id": "task-001",
            "task_revision": 1,
            "not_before": "2099-01-01T01:00:00+09:00",
            "deadline": "2099-01-01T06:00:00+09:00",
            "weekly": False,
            "repository": str(self.repo),
            "code_commit": self.head,
            **TASK,
        }
        result = {
            "brief": {
                "findings": ["実装した"],
                "limitations": ["未実施あり"],
                "next_actions": ["次"],
            },
            "tests": ["112件成功"],
            "experiments": [],
            **extra,
        }
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO nightly_jobs (job_id, project_id, scheduled_date, kind, spec_json,"
                " status, detail, result_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    spec["job_id"],
                    "synthetic",
                    "2099-01-01",
                    "nightly",
                    canonical(spec),
                    status,
                    "状態",
                    canonical(result),
                    "t",
                    "t",
                ),
            )
            db.commit()

    def test_morning_shows_post_experiment_analysis(self):
        self.add_job(
            "COMPLETED",
            analysis={
                "findings": ["実験で差が確認できた"],
                "limitations": ["1回分の結果"],
                "next_actions": ["条件を広げる"],
            },
        )
        self.now = datetime(2099, 1, 1, 8, 0, tzinfo=JST)
        self.daily.morning()
        text = self.slack.posts[0]["text"]
        for fragment in ("実験結果から分かったこと", "実験で差が確認できた", "1回分の結果"):
            self.assertIn(fragment, text)

    def test_pull_request_body_includes_post_experiment_analysis(self):
        self.add_job(
            "COMPLETED", analysis={"findings": ["差が確認できた"], "limitations": ["1回分"]}
        )
        body = research_repo.pr_body(NightlyJobs(self.store).get("synthetic-20990101"), None)
        self.assertIn("## 実験結果から分かったこと\n\n- 差が確認できた", body)
        self.assertIn("## 実験結果の限界\n\n- 1回分", body)

    def test_morning_waits_for_time_and_posts_once(self):
        self.add_job("COMPLETED")
        self.now = datetime(2099, 1, 1, 7, 59, tzinfo=JST)
        self.assertIsNone(self.daily.morning())
        self.now = datetime(2099, 1, 1, 8, 0, tzinfo=JST)
        ts = self.daily.morning(publish_notion=lambda job_id: "https://notion.example/page")
        self.assertIsNotNone(ts)
        self.assertIsNone(self.daily.morning())
        text = self.slack.posts[0]["text"]
        self.assertTrue(text.startswith(f"<@{USER}> "))
        self.assertIsNone(self.slack.posts[0]["thread_ts"])
        # 箇条書きは「•」ではなくMarkdownの「- 」で、markdownブロックとして描画する。
        self.assertNotIn("•", text)
        self.assertIn("- 実装した", text)
        self.assertEqual(self.slack.posts[0]["blocks"][-1]["type"], "markdown")
        for fragment in (
            "task-001 rev 1（完了）",
            "実装した",
            "112件成功",
            "https://notion.example",
        ):
            self.assertIn(fragment, text)
        # 朝の報告のスレッドへの返信は、報告本文を踏まえて応答する。
        self.replies = [{"reply": "了解", "task": None}]
        self.daily.accept(self.message("今日は何を？", "3.1", thread=ts))
        self.run_inbox()
        self.assertIn("実装した", self.prompts[0])

    def nightly_branch(self, files=None, report=None):
        """夜間ジョブの結果を再現する（研究リポジトリの夜間用ブランチへcommitし、mainへ戻す）。"""
        directory = self.root / "state" / "nightly" / "job" / "token"
        directory.mkdir(parents=True)
        branch = nightly_job_branch.branch_name("synthetic-20990101")
        git(self.repo, "checkout", "-q", "-b", branch, self.head)
        for name, text in (files or {}).items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        if files:
            git(self.repo, "add", *files)
            git(self.repo, "commit", "-qm", "nightly")
        (directory / "changes.patch").write_bytes(
            git(self.repo, "diff", "--binary", self.head, branch).encode()
        )
        git(self.repo, "checkout", "-q", "main")
        if report is not None:
            (directory / nightly_job_branch.REPORT_COPY).write_text(report)
        return directory, branch

    def fake_gh(self, existing=""):
        script = self.root / "gh"
        log = self.root / "gh.log"
        log.unlink(missing_ok=True)
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{log}"\n'
            'if [ "$2" = view ]; then\n'
            + (f'  echo "{existing}"; exit 0\n' if existing else "  exit 1\n")
            + "fi\n"
            f'cat > "{self.root}/pr-body.md"\n'
            'echo "https://github.com/example/research/pull/7"\n'
        )
        script.chmod(0o755)
        return script, log

    def test_nightly_changes_become_pull_request(self):
        directory, branch = self.nightly_branch(
            {
                "src.py": "print('夜間の実装')\n",
                "experiments/reports/nightly/synthetic-20990101.html": "<html>実装レポート</html>",
            },
            report="<html>実装レポート</html>",
        )
        self.add_job("COMPLETED", directory=str(directory), branch=branch)
        job = NightlyJobs(self.store).get("synthetic-20990101")
        gh, log = self.fake_gh()
        pull = research_repo.open_pull_request(self.repo, job, gh=gh)
        self.assertEqual(pull["branch"], "research-os/synthetic-20990101")
        self.assertEqual(pull["url"], "https://github.com/example/research/pull/7")
        self.assertEqual(pull["html"], str(directory / nightly_job_branch.REPORT_COPY))
        # mainには入れず、登録したTaskのcommitの上に積んだ夜間用ブランチをそのままpushする。
        self.assertEqual(git(self.origin, "rev-parse", "main").strip(), self.head)
        self.assertEqual(git(self.origin, "rev-parse", branch).strip(), pull["commit"])
        self.assertEqual(git(self.origin, "rev-parse", branch + "^").strip(), self.head)
        files = git(self.origin, "diff", "--name-only", self.head, branch).split()
        self.assertEqual(files, ["experiments/reports/nightly/synthetic-20990101.html", "src.py"])
        calls = log.read_text()
        self.assertIn("pr create --base main --head research-os/synthetic-20990101", calls)
        body = (self.root / "pr-body.md").read_text()
        for fragment in ("task-001", "実装した", "112件成功", "experiments/reports/nightly/"):
            self.assertIn(fragment, body)
        # 作り直しても同じブランチ・既存PRを使う。
        gh, log = self.fake_gh(existing="https://github.com/example/research/pull/7")
        again = research_repo.open_pull_request(self.repo, job, gh=gh)
        self.assertEqual(again["commit"], pull["commit"])
        self.assertNotIn("pr create", log.read_text())

    def test_no_changes_means_no_pull_request(self):
        # 変更がなかった夜はランナーがブランチを消している。ブランチが登録commitのままでも同じ。
        directory = self.root / "state" / "nightly" / "job" / "token"
        directory.mkdir(parents=True)
        self.add_job("COMPLETED", directory=str(directory), branch="research-os/synthetic-20990101")
        job = NightlyJobs(self.store).get("synthetic-20990101")
        gh, log = self.fake_gh()
        self.assertIsNone(research_repo.open_pull_request(self.repo, job, gh=gh))
        git(self.repo, "branch", "research-os/synthetic-20990101", self.head)
        self.assertIsNone(research_repo.open_pull_request(self.repo, job, gh=gh))
        self.assertFalse(log.exists())

    def test_branch_not_matching_job_is_not_pushed(self):
        directory, _ = self.nightly_branch({"src.py": "x\n"})
        self.add_job("COMPLETED", directory=str(directory), branch="main")
        job = NightlyJobs(self.store).get("synthetic-20990101")
        gh, _ = self.fake_gh()
        with self.assertRaises(ResearchError):
            research_repo.open_pull_request(self.repo, job, gh=gh)

    def test_rewritten_history_is_not_pushed(self):
        branch = nightly_job_branch.branch_name("synthetic-20990101")
        git(self.repo, "checkout", "-q", "--orphan", branch)
        (self.repo / "src.py").write_text("x\n")
        git(self.repo, "add", "src.py")
        git(self.repo, "commit", "-qm", "rewrite")
        git(self.repo, "checkout", "-q", "-f", "main")
        self.add_job("COMPLETED", branch=branch)
        job = NightlyJobs(self.store).get("synthetic-20990101")
        gh, _ = self.fake_gh()
        with self.assertRaises(ResearchError):
            research_repo.open_pull_request(self.repo, job, gh=gh)
        self.assertNotIn("research-os/", git(self.origin, "branch", "--list"))

    def test_morning_links_pull_request_and_attaches_report(self):
        directory, branch = self.nightly_branch({"src.py": "x\n"}, report="<html></html>")
        self.add_job("COMPLETED", directory=str(directory), branch=branch)
        opened = []

        def open_pr(repository, job):
            opened.append(job["job_id"])
            return {"branch": "research-os/x", "commit": "c" * 40, "url": "https://g/pull/1"}

        self.daily.open_pr = open_pr
        ts = self.daily.morning()
        text = self.slack.posts[0]["text"]
        self.assertIn("- **PR**：https://g/pull/1", text)
        self.assertIn("「マージ」と返信", text)
        self.assertNotIn("PR未作成", text)
        self.assertEqual(self.slack.uploads[0]["thread_ts"], ts)
        self.assertEqual(
            self.slack.uploads[0]["path"], str(directory / nightly_job_branch.REPORT_COPY)
        )
        # 2回目以降は記録したPRを使い、作り直さない。
        self.daily.pull_request(NightlyJobs(self.store).get("synthetic-20990101"))
        self.assertEqual(opened, ["synthetic-20990101"])

    def test_missing_file_scope_is_explained_in_thread(self):
        directory, _ = self.nightly_branch(report="<html></html>")
        self.add_job("COMPLETED", directory=str(directory))
        self.daily.open_pr = lambda repository, job: {
            "branch": "b",
            "commit": "c" * 40,
            "url": "https://g/pull/1",
        }
        error = SlackError("files.getUploadURLExternal: missing_scope", code="missing_scope")
        with patch.object(self.slack, "upload", side_effect=error):
            ts = self.daily.morning()
        self.assertEqual(self.slack.posts[-1]["thread_ts"], ts)
        self.assertIn("files:write", self.slack.posts[-1]["text"])

    def test_pull_request_failure_keeps_local_diff_in_report(self):
        directory, branch = self.nightly_branch({"src.py": "x\n"})
        self.add_job("COMPLETED", directory=str(directory), branch=branch)

        def broken(repository, job):
            raise ResearchError("pushに失敗しました")

        self.daily.open_pr = broken
        self.daily.morning()
        text = self.slack.posts[0]["text"]
        self.assertIn("変更ファイル（PR未作成）", text)
        self.assertIn("- **PR**：作成できませんでした（pushに失敗しました）", text)

    def test_morning_defers_running_job_until_noon(self):
        self.add_job("RUNNING")
        self.assertIsNone(self.daily.morning())
        self.now = datetime(2099, 1, 1, 12, 0, tzinfo=JST)
        self.daily.morning()
        self.assertIn("実行中", self.slack.posts[0]["text"])

    def test_morning_without_job_still_opens_daily(self):
        self.daily.morning()
        self.assertIn("登録されたTaskがありませんでした", self.slack.posts[0]["text"])
        self.assertEqual(NightlyJobs(self.store).list(), [])

    def test_configuration_rejects_unknown_fields(self):
        path = self.root / "slack-daily.json"
        path.write_text(json.dumps(self.config))
        self.assertEqual(load_slack_daily_config(path).user_id, USER)
        path.write_text(json.dumps({**self.config, "extra": 1}))
        with self.assertRaises(ResearchError):
            load_slack_daily_config(path)

    # ---- 複数の研究（チャンネルごとの振り分け） --------------------------------

    def second_study(self):
        config = settings.DailySettings.model_validate(
            {**self.config, "channel_id": "C0SECOND", "project_id": "second"}
        )
        return slack_daily.Daily(
            self.store,
            config,
            self.bridge,
            self.slack,
            jobs=build_container(self.store).get(INightlyJobQueryRepository),
            files=AtomicFileWriter(),
            intake_api=build_container(self.store).get(IIntakeApi),
            enqueue=build_container(self.store).get(EnqueueCloudJob),
            manage=build_container(self.store).get(ManageCloudJob),
            chat=self.chat,
            clock=lambda: self.now,
        )

    def test_configuration_accepts_studies_and_legacy_form(self):
        path = self.root / "slack-daily.json"
        shared = {"team_id": "T0TEST", "user_id": USER}
        first = {k: self.config[k] for k in settings.StudyChannel.model_fields}
        second = {**first, "channel_id": "C0SECOND", "project_id": "second"}
        path.write_text(json.dumps({**shared, "studies": [first, second]}))
        config = load_slack_daily_config(path)
        self.assertEqual([c.project_id for c in config.dailies()], ["synthetic", "second"])
        self.assertEqual(config.dailies()[1].user_id, USER)
        # 旧形式（1研究）は studies 1件として読む。
        path.write_text(json.dumps(self.config))
        self.assertEqual(
            load_slack_daily_config(path).studies,
            [settings.StudyChannel.model_validate(first)],
        )
        for invalid in (
            [],
            [first, {**second, "channel_id": CHANNEL}],
            [first, {**second, "project_id": "synthetic"}],
        ):
            path.write_text(json.dumps({**shared, "studies": invalid}))
            with self.assertRaises(ResearchError):
                load_slack_daily_config(path)

    def test_each_study_accepts_and_processes_only_its_channel(self):
        second = self.second_study()
        self.assertTrue(self.daily.accept(self.message("一つ目", "1.1")))
        self.assertTrue(second.accept(self.message("二つ目", "1.2", channel="C0SECOND")))
        self.assertFalse(second.accept(self.message("x", "1.3")))
        self.assertEqual([r["text"] for r in self.daily.pending()], ["一つ目"])
        self.assertEqual([r["text"] for r in second.pending()], ["二つ目"])

    def test_morning_report_is_posted_once_per_study(self):
        second = self.second_study()
        self.daily.morning()
        second.morning()
        self.daily.morning()
        second.morning()
        self.assertEqual([p["channel"] for p in self.slack.posts], [CHANNEL, "C0SECOND"])

    def test_service_routes_events_by_channel(self):
        second = self.second_study()
        service = Service(self.store, [self.daily, second], None, status_path=self.root / "s.json")

        def envelope(channel, ts):
            event = self.message("x", ts, channel=channel)
            return json.dumps({"type": "events_api", "payload": {"event": event}})

        for channel, ts in ((CHANNEL, "1.1"), ("C0SECOND", "1.2"), ("C0OTHER", "1.3")):
            service.handle(SilentSocket(), envelope(channel, ts))
        self.assertEqual([r["ts"] for r in self.daily.pending()], ["1.1"])
        self.assertEqual([r["ts"] for r in second.pending()], ["1.2"])

    def test_one_failing_study_does_not_stop_the_others(self):
        second = self.second_study()
        service = Service(self.store, [self.daily, second], None, status_path=self.root / "s.json")

        def broken():
            raise ResearchError("壊れた研究")

        with (
            patch.object(self.daily, "refresh_local", broken),
            patch.object(second, "refresh_local"),
            patch.object(service.wake, "wait", lambda timeout: service.stopping.set()),
        ):
            service.worker()
        self.assertEqual([p["channel"] for p in self.slack.posts], ["C0SECOND"])
        status = json.loads((self.root / "s.json").read_text())
        self.assertEqual(status["worker_error"], {"synthetic": "ResearchError"})

    def test_legacy_rows_are_adopted_by_the_first_study(self):
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO slack_inbox (ts, thread_ts, user_id, text, status, created_at,"
                " updated_at) VALUES ('1.1', '1.1', ?, '旧', 'PENDING', '', '')",
                (USER,),
            )
            db.execute(
                "INSERT INTO slack_morning_reports VALUES ('', '2099-01-01', '1.0', NULL, '')"
            )
            db.commit()
        config = settings.SlackDailyConfig.model_validate(
            {
                "team_id": "T0TEST",
                "user_id": USER,
                "studies": [{k: self.config[k] for k in settings.StudyChannel.model_fields}],
            }
        )
        slack_daily.adopt_legacy(self.store, config)
        self.assertEqual([r["text"] for r in self.daily.pending()], ["旧"])
        self.assertIsNone(self.daily.morning())
        self.assertEqual(self.slack.posts, [])


class SplitTextTests(unittest.TestCase):
    def test_split_respects_limit(self):
        text = "\n".join(["あ" * 30] * 10) + "\n" + "い" * 120
        chunks = split_text(text, limit=100)
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))


class SocketModeTests(unittest.TestCase):
    """平文ソケットで最小WebSocketサーバーを動かし、ack・ping・再接続を確認する。"""

    def serve(self, server, frames, received):
        request = b""
        while b"\r\n\r\n" not in request:
            request += server.recv(4096)
        key = [
            line.split(b":", 1)[1].strip()
            for line in request.split(b"\r\n")
            if line.lower().startswith(b"sec-websocket-key")
        ][0]
        accept = base64.b64encode(hashlib.sha1(key + websocket.GUID).digest())
        server.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
        )
        for opcode, payload in frames:
            server.sendall(bytes([0x80 | opcode, len(payload)]) + payload)
            if opcode == 0x9:
                received.append(self.read_frame(server))
        # クライアントのack（テキスト）を読む。
        while True:
            frame = self.read_frame(server)
            received.append(frame)
            if frame[0] == 0x8:
                break

    def read_frame(self, server):
        head = server.recv(2)
        size = head[1] & 0x7F
        if size == 126:
            size = struct.unpack("!H", server.recv(2))[0]
        mask = server.recv(4)
        data = b""
        while len(data) < size:
            data += server.recv(size - len(data))
        return head[0] & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(data))

    def test_events_are_acked_and_accepted(self):
        client, server = socket.socketpair()
        envelope = {
            "type": "events_api",
            "envelope_id": "env-1",
            "payload": {"event": {"type": "message", "channel": CHANNEL, "text": "hi"}},
        }
        frames = [
            (0x1, json.dumps({"type": "hello"}).encode()),
            (0x9, b"ping"),
            (0x1, json.dumps(envelope).encode()),
            (0x1, json.dumps({"type": "disconnect"}).encode()),
        ]
        received = []
        thread = threading.Thread(target=self.serve, args=(server, frames, received))
        thread.start()

        accepted = []
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = Service(
            Store(temp.name),
            [AcceptingDaily(accepted)],
            LinkApp(),
            status_path=Path(temp.name) / "status.json",
        )
        connections = iter([client])

        def connect(host, port):
            try:
                return next(connections)
            except StopIteration:
                service.stopping.set()
                raise OSError("no more") from None

        with patch("research_os.controllers.services.slack_daily_service.time.sleep"):
            service.listen(connect=connect)
        thread.join(5)
        server.close()
        self.assertEqual(accepted, [{"type": "message", "channel": CHANNEL, "text": "hi"}])
        self.assertIn((0xA, b"ping"), received)
        self.assertIn((0x1, b'{"envelope_id": "env-1"}'), received)
        self.assertTrue(service.wake.is_set())


if __name__ == "__main__":
    unittest.main()


class ModelSettingsTests(unittest.TestCase):
    """Codexのモデル・推論レベルは設定どおりに起動引数へ渡し、不正値は拒否する。"""

    def test_nightly_and_chat_commands_pin_model(self):

        sol = {"model": "gpt-5.6-sol", "reasoning_effort": "high"}
        nightly = codex_process.command("codex", Path("/w"), Path("/d"), sol)
        self.assertIn('model="gpt-5.6-sol"', nightly)
        self.assertIn('model_reasoning_effort="high"', nightly)
        self.assertLess(nightly.index('model="gpt-5.6-sol"'), nightly.index("--cd"))
        chat = slack_daily.chat_command(
            "codex", Path("/r"), Path("/d"), {"model": "gpt-6-astra", "reasoning_effort": "medium"}
        )
        self.assertIn('model="gpt-6-astra"', chat)
        self.assertNotIn("model=", " ".join(codex_process.command("codex", Path("/w"), Path("/d"))))

    def test_invalid_settings_are_rejected(self):

        for bad in (
            {"model": "gpt-5.6-sol"},
            {"model": 'x" -c other="y', "reasoning_effort": "high"},
            {"model": "gpt-5.6-sol", "reasoning_effort": "extreme"},
        ):
            with self.assertRaises(ResearchError):
                codex_process.model_settings(bad)

    def test_bridge_configuration_accepts_optional_codex(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bridge.json"
            base = {
                "base_url": "https://intake.example.invalid",
                "mac_id": "m",
                "projects": {"p": {"repository": "/r", "code_commit": "0" * 40}},
            }
            path.write_text(
                json.dumps({**base, "codex": {"model": "gpt-5.6-sol", "reasoning_effort": "xhigh"}})
            )
            codex = cloudflare_client.configuration(path).codex
            self.assertEqual(codex and codex.reasoning_effort, "xhigh")
            path.write_text(json.dumps({**base, "codex": {"model": "gpt-5.6-sol"}}))
            with self.assertRaises(ResearchError):
                cloudflare_client.configuration(path)


class UploadTests(unittest.TestCase):
    def test_upload_uses_external_upload_flow(self):
        requests = []
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.html"
            path.write_text("<html>レポート</html>")
            client = slack_api.Client("xoxb-0000000000-test", opener=UploadOpener(requests))
            client.upload(CHANNEL, path, thread_ts="1.1", title="実装レポート")
        start, send, complete = requests
        self.assertIn(b"filename=report.html", start.data)
        self.assertEqual(send.data, "<html>レポート</html>".encode())
        self.assertNotIn("Authorization", send.headers)
        fields = dict(urllib.parse.parse_qsl(complete.data.decode()))
        self.assertEqual(fields["channel_id"], CHANNEL)
        self.assertEqual(fields["thread_ts"], "1.1")
        self.assertEqual(json.loads(fields["files"]), [{"id": "F1", "title": "実装レポート"}])
