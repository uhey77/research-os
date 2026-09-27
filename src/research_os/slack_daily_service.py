"""Slack Daily の常駐処理（launchd の KeepAlive で起動する）。

Socket Mode で本人の投稿を受け取り、別スレッドで壁打ち・登録・朝の報告を順番に処理する。
研究ごとにチャンネルを分け、投稿はチャンネルで研究（`Daily`）へ振り分ける。
Slackには受信直後に応答（ack）し、処理の完了を待たない。受信した投稿はSQLiteに保存
してから処理するため、再起動しても未処理の投稿は失われない。
"""

import json
import signal
import threading
import time
from pathlib import Path
from uuid import UUID

from . import cloud_bridge, codex_runner, launchd, slack_api, slack_daily
from .clock import now
from .daily import DAILY_PROJECT
from .nightly_service import token_file
from .notion_http import deliver
from .outbox import Outbox
from .slack_daily import Daily, configuration
from .store import Store, atomic_write
from .sync import immediate_config
from .validation import ResearchError, canonical

LABEL = "com.research-os.slack-daily"


def notion_daily(store, job_id):
    """夜間ジョブの最終状態でDailyを作り直し、Notionへ保存してページURLを返す。"""
    config = immediate_config(store)
    if config is None:
        return None
    job = codex_runner.report(store, job_id, refresh=True)
    saved = job["result"]["daily"]
    result = deliver(
        store,
        DAILY_PROJECT,
        saved["experiment_id"],
        config["notion_destination"],
        config["data_source_id"],
        config["research_page_id"],
        # 夜間Codexの実装レポートHTMLがあればDailyページに添付する。
        attachment=codex_runner.saved_report(job["result"].get("directory")),
    )
    if result["status"] != "SUCCEEDED":
        return None
    event = next(e for e in Outbox(store).list() if e["event_id"] == result["event_id"])
    return "https://www.notion.so/" + UUID(event["external_id"]).hex


class Service:
    def __init__(self, store, dailies, app_client, *, status_path):
        self.store = store
        self.dailies = {daily.config["channel_id"]: daily for daily in dailies}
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
            errors = {}
            for daily in self.dailies.values():
                if self.stopping.is_set():
                    break
                # ある研究の失敗で、他の研究の朝の報告・返信を止めない。
                try:
                    self.run_once(daily)
                except Exception as exc:
                    # SlackErrorはAPIのエラーコードだけを持つ（トークン・本文は含まない）。
                    code = getattr(exc, "code", None)
                    errors[daily.config["project_id"]] = type(exc).__name__ + (
                        f": {code}" if code else ""
                    )
            if errors:
                self.status(worker_error=errors)
            self.wake.wait(30)
            self.wake.clear()

    def run_once(self, daily):
        daily.refresh_local()
        daily.morning(publish_notion=lambda job_id: notion_daily(self.store, job_id))
        for row in daily.pending():
            if self.stopping.is_set():
                break
            daily.process(row)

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
            daily = self.dailies.get(event.get("channel")) if isinstance(event, dict) else None
            if daily is not None and daily.accept(event):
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
    slack_daily.adopt_legacy(store, config)
    dailies = [
        Daily(store, study, args.bridge_config, bot, codex=args.codex, intake_client=intake_client)
        for study in slack_daily.study_configs(config)
    ]
    return Service(store, dailies, app, status_path=store.root / "slack-daily-status.json")


def launchd_write(store, config_path, bridge_path, intake_token_path, output, *, codex="codex"):
    config_path, bridge_path, intake_token_path, output = launchd.absolute(
        config_path, bridge_path, intake_token_path, output
    )
    configuration(config_path)
    cloud_bridge.configuration(bridge_path)
    token_file(intake_token_path)
    slack_api.read_token(store, "bot")
    slack_api.read_token(store, "app")
    executable = launchd.trusted_codex(codex)
    return launchd.write_plist(
        store,
        output,
        label=LABEL,
        module="research_os.slack_daily_service",
        arguments=[
            "--config",
            str(config_path),
            "--bridge-config",
            str(bridge_path),
            "--intake-token-file",
            str(intake_token_path),
            "--codex",
            executable,
        ],
        codex=executable,
        log_name="slack-daily",
        schedule={"KeepAlive": True, "ThrottleInterval": 30},
    )


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="Slack Dailyの常駐処理")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--bridge-config", type=Path, required=True)
    parser.add_argument("--intake-token-file", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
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
