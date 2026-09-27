"""壁打ちをClaude（サブスクリプションの枠内）で行う場合のテスト。実際のモデル呼び出しはしない。"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_os import claude_runner, slack_daily
from research_os.store import Store
from research_os.validation import ResearchError

CONFIG = {
    "team_id": "T0TEST",
    "channel_id": "C0TEST",
    "user_id": "U0TEST",
    "project_id": "synthetic",
    "morning_time": "08:00",
    "night_start": "01:00",
    "night_deadline": "06:00",
}
CLAUDE = {"model": "opus", "reasoning_effort": "high"}
REPLY = {"reply": "昨夜の結果を読みました。", "task": None}

# 偽のclaude：`auth status` と `-p` だけに答え、受け取った引数・環境・入力を記録する。
FAKE_CLAUDE = """#!{python}
import json, os, sys, time
from pathlib import Path
log = Path({log!r})
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True, "authMethod": {method!r}, "subscriptionType": "pro"}}))
    sys.exit(0)
log.write_text(json.dumps({{
    "argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ), "stdin": sys.stdin.read(),
}}))
events = [
    {{"type": "system", "subtype": "init", "apiKeySource": {source!r}, "tools": ["Read"]}},
    {{"type": "assistant", "message": {{"content": [
        {{"type": "tool_use", "name": "Read", "input": {{"file_path": "/r/implementation_status.md"}}}}
    ]}}}},
    {{"type": "result", "subtype": "success", "is_error": False,
      "structured_output": {reply!r}}},
]
for event in events:
    print(json.dumps(event, ensure_ascii=False), flush=True)
time.sleep(1.5)  # 途中経過を読む間（1秒ごと）より長く動かす。
"""


class StatusSlack:
    def __init__(self):
        self.statuses = []

    def set_status(self, channel, thread_ts, status, loading_messages=None):
        self.statuses.append(loading_messages)


class ClaudeChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.bridge = self.root / "bridge.json"
        self.bridge.write_text(
            json.dumps(
                {
                    "base_url": "https://intake.example.invalid",
                    "mac_id": "test-mac",
                    "projects": {
                        "synthetic": {"repository": str(self.repo), "code_commit": "0" * 40}
                    },
                }
            )
        )
        self.store = Store(self.root / "state")
        (self.store.root / "nightly").mkdir(parents=True, exist_ok=True)
        self.log = self.root / "claude-call.json"

    def fake_claude(self, *, method="claude.ai", source="none", reply=REPLY):
        path = self.root / "claude"
        path.write_text(
            FAKE_CLAUDE.format(
                python=sys.executable, log=str(self.log), method=method, source=source, reply=reply
            )
        )
        path.chmod(0o700)
        return path

    def daily(self, claude, slack=None):
        return slack_daily.Daily(
            self.store,
            {**CONFIG, "chat_claude": CLAUDE},
            self.bridge,
            slack or StatusSlack(),
            claude=str(claude),
        )

    def test_chat_claude_selects_claude(self):
        daily = self.daily(self.fake_claude())
        self.assertEqual(daily.chat.__func__, slack_daily.Daily._claude_chat)
        codex = slack_daily.Daily(self.store, CONFIG, self.bridge, StatusSlack())
        self.assertEqual(codex.chat.__func__, slack_daily.Daily._codex_chat)

    def test_reply_via_subscription_read_only(self):
        slack = StatusSlack()
        daily = self.daily(self.fake_claude(), slack)
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test", "ANTHROPIC_BASE_URL": "x"}):
            self.assertEqual(daily.chat("プロンプト", "1700000000.000001"), REPLY)
        call = json.loads(self.log.read_text())
        argv = call["argv"]
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
        for flag in ("-p", "--restricted", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(self.store.root / "nightly"))
        self.assertEqual(call["cwd"], str(self.repo))
        self.assertEqual(call["stdin"], "プロンプト")
        # API資格情報は渡さない（サブスクリプションの枠内で動かす）。
        self.assertFalse([k for k in call["env"] if k.startswith("ANTHROPIC_")])
        self.assertIn("USER", call["env"])
        self.assertIn(["読んでいます：implementation_status.md"], slack.statuses)

    def test_non_subscription_login_is_refused_before_running(self):
        daily = self.daily(self.fake_claude(method="api_key"))
        with self.assertRaises(ResearchError):
            daily.chat("プロンプト", "1700000000.000001")
        self.assertFalse(self.log.exists())

    def test_api_key_run_is_discarded(self):
        daily = self.daily(self.fake_claude(source="ANTHROPIC_API_KEY"))
        with self.assertRaises(ResearchError):
            daily.chat("プロンプト", "1700000000.000001")

    def test_invalid_reply_is_rejected(self):
        daily = self.daily(self.fake_claude(reply={"reply": "", "task": None}))
        with self.assertRaises(ResearchError):
            daily.chat("プロンプト", "1700000000.000001")


class ClaudeSettingsTests(unittest.TestCase):
    def test_model_settings(self):
        self.assertEqual(claude_runner.model_settings(CLAUDE), CLAUDE)
        self.assertIsNone(claude_runner.model_settings(None))
        for bad in (
            {"model": "opus"},
            {"model": "opus --tools Bash", "reasoning_effort": "high"},
            {"model": "opus", "reasoning_effort": "ultra"},
        ):
            with self.assertRaises(ResearchError):
                claude_runner.model_settings(bad)

    def test_configuration_accepts_optional_chat_claude(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "slack-daily.json"
            path.write_text(json.dumps({**CONFIG, "chat_claude": CLAUDE}))
            self.assertEqual(slack_daily.configuration(path)["chat_claude"], CLAUDE)
            path.write_text(json.dumps({**CONFIG, "chat_claude": {"model": "opus"}}))
            with self.assertRaises(ResearchError):
                slack_daily.configuration(path)

    def test_command_has_no_write_shell_or_network_tools(self):
        command = claude_runner.command("claude", {"type": "object"}, CLAUDE)
        self.assertEqual(command[command.index("--tools") + 1], "Read,Grep,Glob")
        for tool in ("Bash", "Write", "Edit", "WebFetch", "WebSearch"):
            self.assertNotIn(tool, " ".join(command))
        self.assertNotIn("--add-dir", command)

    def test_activity(self):
        def event(*blocks):
            return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})

        read = {"type": "tool_use", "name": "Read", "input": {"file_path": "/r/a/plan.md"}}
        grep = {"type": "tool_use", "name": "Grep", "input": {"pattern": "x"}}
        final = {"type": "tool_use", "name": "StructuredOutput", "input": REPLY}
        self.assertEqual(slack_daily.activity(event(read)), "読んでいます：plan.md")
        self.assertEqual(slack_daily.activity(event(grep)), "リポジトリを調べています…")
        self.assertIsNone(slack_daily.activity(event(final)))
        self.assertIsNone(slack_daily.activity(event({"type": "text", "text": '{"reply": ""}'})))
        self.assertEqual(
            slack_daily.activity(event({"type": "text", "text": "計画を確認します"})),
            "計画を確認します",
        )


if __name__ == "__main__":
    unittest.main()
