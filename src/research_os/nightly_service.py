"""Bounded polling and LaunchAgent generation. Installation remains explicit."""

import os
import plistlib
import shutil
import signal
import stat
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from . import cloud_bridge, slack_daily, task_refs
from .clock import JST, now
from .nightly_jobs import ACTIVE, NightlyJobs, timestamp
from .store import atomic_write
from .validation import ResearchError, identifier

LABEL = "com.research-os.nightly"
MAX_PAGES = 10


def poll(
    store,
    config_path,
    *,
    executable="codex",
    subscription_only_confirmed=False,
    run_experiments=False,
    publish=False,
    client=None,
    clock=None,
):
    """At most one job per invocation; never accumulate yesterday's work.

    Slack Dailyの「登録」で入れたTaskだけを実行する。別経路で登録されたTaskは取得しない。
    """
    config = cloud_bridge.configuration(config_path)
    client = client or cloud_bridge.Client(
        config["base_url"], os.environ.get("RESEARCH_OS_MAC_TOKEN")
    )
    if not subscription_only_confirmed:
        raise ResearchError("--subscription-only-confirmedが必要です")
    jobs = NightlyJobs(store)
    cloud_bridge.Journal(store)
    # Probe ownership before deciding an interrupted worker needs reconciliation.
    with cloud_bridge.exclusive(store):
        with store.connection() as db:
            pending = db.execute(
                "SELECT * FROM cloud_bridge WHERE phase<>'ACK' ORDER BY updated_at,job_id"
            ).fetchall()
            known = {r[0] for r in db.execute("SELECT job_id FROM cloud_bridge")}
        if pending:
            job_id = pending[0]["job_id"]
        else:
            job_id = None
            if any(j["status"] in ACTIVE for j in jobs.list()):
                return {"status": "BLOCKED", "detail": "ローカルの実行中・未照合ジョブがあります"}
    if pending:
        # run holds the same exclusive lock again; a concurrently active worker is not quarantined.
        return cloud_bridge.run(
            store,
            job_id,
            config_path,
            executable=executable,
            subscription_only_confirmed=True,
            run_experiments=run_experiments,
            publish=publish,
            client=client,
        )
    current = clock() if clock else datetime.now().timestamp()
    today = datetime.fromtimestamp(current, JST).date().isoformat()
    candidates, skipped, unregistered = [], 0, 0
    if len(config["projects"]) > 16:
        raise ResearchError("定期取得の許可projectは16件以内です")
    for project in sorted(config["projects"]):
        cursor = ""
        for _ in range(MAX_PAGES):
            response = client.request("jobs?" + urlencode({"project_id": project, "after": cursor}))
            rows = response.get("jobs")
            following = response.get("next_cursor")
            if not isinstance(rows, list) or len(rows) > 50:
                raise ResearchError("ジョブ一覧の応答が不正です")
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("spec"), dict):
                    raise ResearchError("ジョブ一覧の形式が不正です")
                cloud_spec = row["spec"]
                if cloud_spec.get("project_id") != project:
                    raise ResearchError("一覧のprojectが不正です")
                spec = task_refs.validate_reference(cloud_spec)
                if row.get("status") != "PENDING" or row.get("cancel_requested") is not False:
                    continue
                if spec["job_id"] in known:
                    continue
                if spec["scheduled_date"] != today or timestamp(spec["deadline"]) <= current:
                    skipped += 1
                    continue
                if not slack_daily.registered_in_daily(store, spec):
                    unregistered += 1
                    continue
                if timestamp(spec["not_before"]) <= current:
                    candidates.append(spec)
            if following is None:
                break
            identifier(following, "next_cursor")
            if following <= cursor:
                raise ResearchError("一覧のページカーソルが進んでいません")
            cursor = following
        else:
            raise ResearchError("一覧の上限を超えました。古いジョブの整理が必要です")
    if not candidates:
        return {
            "status": "IDLE",
            "skipped_outside_today_or_expired": skipped,
            "skipped_not_registered_in_daily": unregistered,
        }
    selected = min(candidates, key=lambda spec: (timestamp(spec["not_before"]), spec["job_id"]))
    handoff_time = clock() if clock else datetime.now().timestamp()
    if selected["scheduled_date"] != datetime.fromtimestamp(handoff_time, JST).date().isoformat():
        return {"status": "IDLE", "detail": "一覧取得中にJST予定日を過ぎました"}
    # run rereads the Task and checks its revision and deadline before acquiring ownership.
    return cloud_bridge.run(
        store,
        selected["job_id"],
        config_path,
        executable=executable,
        subscription_only_confirmed=True,
        run_experiments=run_experiments,
        publish=publish,
        client=client,
        expected_spec=selected,
    )


def token_file(path):
    """Read a user-owned regular 0600 file without following symlinks."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ResearchError("tokenファイルは本人所有・0600の通常ファイルにしてください")
        data = stream.read(513)
    if len(data) > 512:
        raise ResearchError("tokenファイルが大きすぎます")
    try:
        token = data.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ResearchError("tokenファイルの形式が不正です") from exc
    # Validate using the same rules as HTTP authentication, without making a request.
    cloud_bridge.Client("http://127.0.0.1", token)
    return token


def launchd_write(
    store,
    config_path,
    token_path,
    output,
    *,
    executable="codex",
    subscription_only_confirmed=False,
    run_experiments=False,
    publish=False,
):
    if not subscription_only_confirmed:
        raise ResearchError("--subscription-only-confirmedが必要です")
    config_path, token_path, output = (
        Path(p).expanduser().absolute() for p in (config_path, token_path, output)
    )
    cloud_bridge.configuration(config_path)
    token_file(token_path)
    codex = shutil.which(str(executable))
    if not codex:
        raise ResearchError("信頼するCodex実行ファイルを--codexで指定してください")
    if output.exists():
        raise ResearchError("既存plistは上書きしません。別の出力先を指定してください")
    python = str(Path(sys.executable).absolute())  # Preserve the virtualenv symlink.
    arguments = [
        python,
        "-m",
        "research_os.nightly_service",
        "--state-dir",
        str(store.root),
        "--config",
        str(config_path),
        "--token-file",
        str(token_path),
        "--codex",
        codex,
        "--subscription-only-confirmed",
    ]
    if run_experiments:
        arguments.append("--run-experiments")
    if publish:
        arguments.append("--publish-daily")
    logs = store.root / "service-logs"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    plist = {
        "Label": LABEL,
        "ProgramArguments": arguments,
        "WorkingDirectory": str(store.root),
        "RunAtLoad": True,
        "StartInterval": 60,
        "ProcessType": "Background",
        "ExitTimeOut": 30,
        "Umask": 0o077,
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            "PATH": os.pathsep.join(
                dict.fromkeys(
                    [
                        str(Path(codex).parent),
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
        "StandardOutPath": str(logs / "launchd.out.log"),
        "StandardErrorPath": str(logs / "launchd.err.log"),
    }
    atomic_write(output, plistlib.dumps(plist))
    return {"status": "GENERATED", "plist": str(output), "label": LABEL, "installed": False}


def main(argv=None):
    import argparse

    from .store import Store
    from .validation import canonical

    parser = argparse.ArgumentParser(description="launchd用の1回分の取得処理")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--subscription-only-confirmed", action="store_true")
    parser.add_argument("--run-experiments", action="store_true")
    parser.add_argument("--publish-daily", action="store_true")
    args = parser.parse_args(argv)

    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        config = cloud_bridge.configuration(args.config)
        client = cloud_bridge.Client(config["base_url"], token_file(args.token_file))
        result = poll(
            Store(args.state_dir),
            args.config,
            executable=args.codex,
            subscription_only_confirmed=args.subscription_only_confirmed,
            run_experiments=args.run_experiments,
            publish=args.publish_daily,
            client=client,
        )
        # Idle polling does not grow logs; persist only the latest non-secret status.
        result["observed_at"] = now()
        atomic_write(args.state_dir / "service-status.json", canonical(result).encode())
        return (
            2
            if (
                result["status"] in {"UNKNOWN", "FINISH_PENDING", "BLOCKED"}
                or result.get("local_outcome") in {"FAILED", "HELD", "CANCELLED", "UNKNOWN"}
            )
            else 0
        )
    except KeyboardInterrupt:
        return 130
    except Exception:
        # Avoid logging authentication, local paths or untrusted provider diagnostics repeatedly.
        atomic_write(
            args.state_dir / "service-status.json",
            canonical(
                {
                    "status": "ERROR",
                    "observed_at": now(),
                    "detail": "check configuration or connectivity; no automatic execution retry",
                }
            ).encode(),
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
