"""Slack Daily の常駐処理（launchd の KeepAlive で起動する）。

Socket Mode で本人の投稿を受け取り、別スレッドで壁打ち・登録・朝の報告を順番に処理する。
Slackには受信直後に応答（ack）し、処理の完了を待たない。受信した投稿はSQLiteに保存
してから処理するため、再起動しても未処理の投稿は失われない。
"""

import json
import os
import plistlib
import shutil
import signal
import sys
import threading
import time
from pathlib import Path
from uuid import UUID

from . import cloud_bridge, codex_runner, slack_api
from .clock import now
from .daily import DAILY_PROJECT
from .nightly_service import token_file
from .notion_http import deliver
from .outbox import Outbox
from .slack_daily import Daily, configuration
from .store import Store, atomic_write
from .validation import ResearchError, canonical

LABEL = "com.research-os.slack-daily"


def notion_daily(store, job_id):
    """夜間ジョブの最終状態でDailyを作り直し、Notionへ保存してページURLを返す。"""
    path = store.root / "immediate-sync.json"
    if not path.exists():
        return None
    config = json.loads(path.read_text())
    job = codex_runner.report(store, job_id, refresh=True)
    saved = job["result"]["daily"]
    result = deliver(
        store,
        DAILY_PROJECT,
        saved["experiment_id"],
        config["notion_destination"],
        config["data_source_id"],
    )
    if result["status"] != "SUCCEEDED":
        return None
    event = next(e for e in Outbox(store).list() if e["event_id"] == result["event_id"])
    return "https://www.notion.so/" + UUID(event["external_id"]).hex


class Service:
    def __init__(self, store, daily, app_client, *, status_path):
        self.store = store
        self.daily = daily
        self.app_client = app_client
        self.status_path = status_path
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.connected = False

    def status(self, **extra):
        atomic_write(
            self.status_path,
            canonical({"observed_at": now(), "connected": self.connected, **extra}).encode(),
        )

    def worker(self):
        while not self.stopping.is_set():
            try:
                self.daily.refresh_local()
                self.daily.morning(publish_notion=lambda job_id: notion_daily(self.store, job_id))
                for row in self.daily.pending():
                    if self.stopping.is_set():
                        break
                    self.daily.process(row)
            except Exception as exc:
                # SlackErrorはAPIのエラーコードだけを持つ（トークン・本文は含まない）。
                code = getattr(exc, "code", None)
                self.status(worker_error=type(exc).__name__ + (f": {code}" if code else ""))
            self.wake.wait(30)
            self.wake.clear()

    def handle(self, ws, raw):
        message = json.loads(raw)
        kind = message.get("type")
        envelope = message.get("envelope_id")
        if envelope:
            # 3秒以内の応答が必要なため、保存より先にackする（取りこぼしは再送で補う）。
            ws.send_text(json.dumps({"envelope_id": envelope}))
        if kind == "disconnect":
            return False
        if kind == "events_api":
            event = (message.get("payload") or {}).get("event")
            if self.daily.accept(event):
                self.wake.set()
        return True

    def listen(self, connect=None):
        from .websocket import Closed, WebSocket

        backoff = 1
        while not self.stopping.is_set():
            ws = None
            try:
                ws = WebSocket(self.app_client.socket_url(), connect=connect)
                ws.settimeout(60)
                self.connected, backoff = True, 1
                self.status()
                while not self.stopping.is_set():
                    try:
                        raw = ws.receive()
                    except TimeoutError:
                        ws.send_frame(0x9, b"keepalive")
                        continue
                    if not self.handle(ws, raw):
                        break
            except (Closed, OSError, ResearchError, ValueError) as exc:
                self.status(listen_error=type(exc).__name__)
            finally:
                self.connected = False
                if ws is not None:
                    ws.close()
            if not self.stopping.is_set():
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)


def build(args):
    store = Store(args.state_dir)
    config = configuration(args.config)
    bot = slack_api.Client(slack_api.read_token(store, "bot"))
    app = slack_api.Client(slack_api.read_token(store, "app"))
    bridge = cloud_bridge.configuration(args.bridge_config)
    intake_client = cloud_bridge.Client(
        bridge["base_url"],
        token_file(args.intake_token_file),
        token_name="RESEARCH_OS_INTAKE_TOKEN",
    )
    daily = Daily(
        store,
        config,
        args.bridge_config,
        bot,
        codex=args.codex,
        claude=args.claude,
        intake_client=intake_client,
    )
    return Service(store, daily, app, status_path=store.root / "slack-daily-status.json")


def launchd_write(
    store, config_path, bridge_path, intake_token_path, output, *, codex="codex", claude="claude"
):
    config_path, bridge_path, intake_token_path, output = (
        Path(p).expanduser().absolute()
        for p in (config_path, bridge_path, intake_token_path, output)
    )
    config = configuration(config_path)
    cloud_bridge.configuration(bridge_path)
    token_file(intake_token_path)
    slack_api.read_token(store, "bot")
    slack_api.read_token(store, "app")
    executable = shutil.which(str(codex))
    if not executable:
        raise ResearchError("信頼するCodex実行ファイルを--codexで指定してください")
    # 壁打ちをClaudeで行う設定のときだけ、claude実行ファイルを絶対パスで渡す。
    chat_claude = shutil.which(str(claude)) if config.get("chat_claude") else None
    if config.get("chat_claude") and not chat_claude:
        raise ResearchError("信頼するclaude実行ファイルを--claudeで指定してください")
    if output.exists():
        raise ResearchError("既存plistは上書きしません。別の出力先を指定してください")
    python = str(Path(sys.executable).absolute())
    logs = store.root / "service-logs"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [
            python,
            "-m",
            "research_os.slack_daily_service",
            "--state-dir",
            str(store.root),
            "--config",
            str(config_path),
            "--bridge-config",
            str(bridge_path),
            "--intake-token-file",
            str(intake_token_path),
            "--codex",
            executable,
            *(["--claude", chat_claude] if chat_claude else []),
        ],
        "WorkingDirectory": str(store.root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "ExitTimeOut": 30,
        "Umask": 0o077,
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            "PATH": os.pathsep.join(
                dict.fromkeys(
                    [
                        str(Path(executable).parent),
                        *([str(Path(chat_claude).parent)] if chat_claude else []),
                        str(Path(python).parent),
                        "/opt/homebrew/bin",
                        "/usr/local/bin",
                        "/usr/bin",
                        "/bin",
                        "/usr/sbin",
                        "/sbin",
                    ]
                )
            ),
        },
        "StandardOutPath": str(logs / "slack-daily.out.log"),
        "StandardErrorPath": str(logs / "slack-daily.err.log"),
    }
    atomic_write(output, plistlib.dumps(plist))
    return {"status": "GENERATED", "plist": str(output), "label": LABEL, "installed": False}


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="Slack Dailyの常駐処理")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--bridge-config", type=Path, required=True)
    parser.add_argument("--intake-token-file", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--claude", default="claude")
    args = parser.parse_args(argv)
    service = build(args)

    def terminate(signum, frame):
        service.stopping.set()
        service.wake.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    worker = threading.Thread(target=service.worker, daemon=True)
    worker.start()
    try:
        service.listen()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
