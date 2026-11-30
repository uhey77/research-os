"""Temporary real macOS LaunchAgent against an empty loopback intake; no Codex."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from research_os.domain.models.validation import canonical
from research_os.infrastructures.launchd.nightly_launchd import launchd_write
from research_os.infrastructures.sqlite.store import Store


class EmptyIntakeServer(ThreadingHTTPServer):
    """空の受付APIの代わり。正しいトークンでの取得の時刻を記録する。"""

    def __init__(self, secret):
        super().__init__(("127.0.0.1", 0), EmptyIntakeHandler)
        self.secret = secret
        self.requests = []


class EmptyIntakeHandler(BaseHTTPRequestHandler):
    server: EmptyIntakeServer

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer " + self.server.secret:
            self.send_error(401)
            return
        self.server.requests.append(time.monotonic())
        body = b'{"jobs":[],"next_cursor":null}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    secret = "synthetic-launchd-only-" * 3
    server = EmptyIntakeServer(secret)
    requests = server.requests
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    label = f"com.research-os.nightly.check-{os.getpid()}"
    target = f"gui/{os.getuid()}/{label}"
    loaded = False
    try:
        with tempfile.TemporaryDirectory(prefix="research-launchd-check-") as directory:
            root = Path(directory)
            store = Store(root / "state")
            config, token, output = root / "config.json", root / "token", root / "check.plist"
            config.write_text(
                canonical(
                    {
                        "base_url": f"http://127.0.0.1:{server.server_port}",
                        "mac_id": "synthetic-mac",
                        "projects": {
                            "synthetic": {"repository": str(root), "code_commit": "0" * 40}
                        },
                    }
                )
            )
            token.write_text(secret)
            token.chmod(0o600)
            launchd_write(
                store,
                config,
                token,
                output,
                executable=sys.executable,
                subscription_only_confirmed=True,
            )
            plist = plistlib.loads(output.read_bytes())
            plist["Label"] = label
            plist["StartInterval"] = 2  # Shortened for test only; production generator stays 60.
            output.write_bytes(plistlib.dumps(plist))
            subprocess.run(["plutil", "-lint", str(output)], check=True, capture_output=True)
            subprocess.run(
                ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(output)], check=True
            )
            loaded = True
            try:
                end = time.monotonic() + 35
                status_path = store.root / "service-status.json"
                while time.monotonic() < end:
                    if len(requests) >= 2 and status_path.exists():
                        status = json.loads(status_path.read_text())
                        if status.get("status") == "IDLE":
                            break
                    time.sleep(0.2)
                else:
                    # Local test data only. No actual account credentials in these logs.
                    logs = store.root / "service-logs" / "launchd.err.log"
                    raise RuntimeError(
                        "LaunchAgent did not poll twice: "
                        + (logs.read_text()[-2000:] if logs.exists() else "no stderr")
                    )
            finally:
                subprocess.run(["launchctl", "bootout", target], check=True)
                loaded = False
            registered = (
                subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0
            )
            assert not registered
            print(
                json.dumps(
                    {
                        "status": "PASS",
                        "polls": len(requests),
                        "service_status": status["status"],
                        "temporary_agent_removed": not registered,
                        "codex_runs": 0,
                    }
                )
            )
    finally:
        if loaded:
            subprocess.run(["launchctl", "bootout", target], check=False)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == "__main__":
    main()
