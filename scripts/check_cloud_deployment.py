"""Explicit remote smoke check using a temporary repository and fake Codex only."""

import argparse
import contextlib
import io
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from research_os.controllers.container import build_container

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import test_nightly  # noqa: E402
from research_os.controllers.cli import main  # noqa: E402
from research_os.domain.models import task_refs  # noqa: E402
from research_os.domain.models.validation import canonical  # noqa: E402
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.usecase.nightly import cloud_bridge, cloud_poll
from test_cloud_bridge import install_task  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--base-url", required=True)
parser.add_argument("--secrets-file", type=Path, required=True)
parser.add_argument("--evidence-dir", type=Path, required=True)
args = parser.parse_args()
if args.evidence_dir.exists():
    parser.error(
        "Evidence directory already exists; inspect the previous remote job before retrying"
    )
args.evidence_dir.mkdir(parents=True, mode=0o700)
secrets = json.loads(args.secrets_file.read_text())
os.environ["RESEARCH_OS_INTAKE_TOKEN"] = secrets["INTAKE_TOKEN"]
os.environ["RESEARCH_OS_MAC_TOKEN"] = secrets["MAC_TOKEN"]
fixture = test_nightly.NightlyTests()
fixture.setUp()
results = {}
try:
    fixture.spec["job_id"] = "cloud-smoke-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    for key in ("not_before", "deadline"):
        fixture.spec[key] = datetime.fromisoformat(fixture.spec[key]).isoformat(
            timespec="milliseconds"
        )
    install_task(fixture)
    config_path = fixture.root / "cloud.json"
    settings = {
        "base_url": args.base_url,
        "mac_id": "local-mac",
        "projects": {"synthetic": {"repository": str(fixture.repo), "code_commit": fixture.commit}},
    }
    config_path.write_text(canonical(settings))
    cloudflare_client.configuration(config_path)
    ref_path = fixture.root / "reference.json"

    def command(action, target):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(
                [
                    "--state-dir",
                    str(fixture.store.root),
                    "nightly",
                    action,
                    str(target),
                    "--config",
                    str(config_path),
                ]
            )
        if code != 0:
            raise RuntimeError("Smoke operation failed: " + action)
        return json.loads(output.getvalue())

    ref_path.write_text(canonical(task_refs.reference(fixture.spec)))
    results["register"] = command("cloud-register", ref_path)
    results["replay"] = command("cloud-register", ref_path)
    fixture.spec["task_revision"] = 2
    install_task(fixture)
    settings["projects"]["synthetic"]["code_commit"] = fixture.commit
    config_path.write_text(canonical(settings))
    ref_path.write_text(canonical(task_refs.reference(fixture.spec)))
    results["revise"] = command("cloud-revise", ref_path)
    results["run"] = (
        build_container(fixture.store)
        .get(cloud_poll.PollCloudJobs)
        .execute(
            config_path,
            executable=str(fixture.fake()),
            subscription_only_confirmed=True,
        )
    )
    if results["run"]["status"] != "ACK":
        raise RuntimeError("Inspect saved remote/local state before retrying")
    results["show"] = command("cloud-show", fixture.spec["job_id"])
    assert results["show"]["remote_status"] == "COMPLETED"
    results["cancel_terminal"] = command("cloud-cancel", fixture.spec["job_id"])
    assert results["cancel_terminal"]["cancel_effect"] == "ALREADY_TERMINAL"
    results["repeat_run"] = (
        build_container(fixture.store)
        .get(cloud_bridge.RunCloudJob)
        .execute(fixture.spec["job_id"], config_path)
    )
    assert results["repeat_run"]["status"] == "ACK"
    print(
        canonical(
            {
                "job_id": fixture.spec["job_id"],
                "status": "COMPLETED",
                "evidence": str(args.evidence_dir.resolve()),
            }
        )
    )
finally:
    (args.evidence_dir / "checks.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2)
    )
    shutil.copytree(fixture.root, args.evidence_dir / "fixture")
    fixture.doCleanups()
