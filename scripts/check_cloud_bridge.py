"""Local Miniflare integration helper. Only a synthetic executable, never real Codex."""

import contextlib
import io
import json
import sys
from datetime import datetime
from pathlib import Path

from research_os.controllers.container import build_container

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import test_nightly  # noqa: E402
from research_os.controllers.cli import main  # noqa: E402
from research_os.domain.models import task_refs  # noqa: E402
from research_os.domain.models.nightly_job.repository import (  # noqa: E402
    INightlyJobQueryRepository,
)
from research_os.domain.models.validation import canonical  # noqa: E402
from research_os.usecase.nightly import cloud_bridge, cloud_poll
from test_cloud_bridge import install_task  # noqa: E402
from test_nightly_service import register_in_daily  # noqa: E402

fixture = test_nightly.NightlyTests()
fixture.setUp()
try:
    for key in ("not_before", "deadline"):
        fixture.spec[key] = datetime.fromisoformat(fixture.spec[key]).isoformat(
            timespec="milliseconds"
        )
    install_task(fixture)
    spec = task_refs.reference(fixture.spec)
    print(canonical(spec), flush=True)
    connection = json.loads(sys.stdin.readline())
    config = fixture.root / "cloud.json"
    config.write_text(
        canonical(
            {
                "base_url": connection["base_url"],
                "mac_id": "local-mac",
                "projects": {
                    "synthetic": {"repository": str(fixture.repo), "code_commit": fixture.commit}
                },
            }
        )
    )
    reference_file = fixture.root / "reference.json"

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
                    str(config),
                ]
            )
        assert code == 0, output.getvalue()
        return json.loads(output.getvalue())

    reference_file.write_text(canonical(spec))
    assert command("cloud-register", reference_file)["status"] == "ACK"
    assert command("cloud-register", reference_file)["status"] == "ACK"
    fixture.spec["task_revision"] = 2
    install_task(fixture)
    spec = task_refs.reference(fixture.spec)
    settings = json.loads(config.read_text())
    settings["projects"]["synthetic"]["code_commit"] = fixture.commit
    config.write_text(canonical(settings))
    reference_file.write_text(canonical(spec))
    assert command("cloud-revise", reference_file)["status"] == "ACK"
    assert command("cloud-revise", reference_file)["status"] == "ACK"
    assert command("cloud-show", spec["job_id"])["spec"] == spec
    if "--cancel" in sys.argv:
        assert command("cloud-cancel", spec["job_id"])["cancel_effect"] == "CANCELLED"
        assert command("cloud-cancel", spec["job_id"])["cancel_effect"] == "CANCELLED"
        assert build_container(fixture.store).get(INightlyJobQueryRepository).find_all() == []
        sys.exit(0)
    # 夜間ジョブはSlack Dailyで登録したTaskだけを実行する。
    register_in_daily(fixture.store, spec)
    result = (
        build_container(fixture.store)
        .get(cloud_poll.PollCloudJobs)
        .execute(
            config,
            executable=str(fixture.fake()),
            subscription_only_confirmed=True,
        )
    )
    assert result["status"] == "ACK", result
    jobs = build_container(fixture.store).get(INightlyJobQueryRepository)
    assert jobs.find_by_id(spec["job_id"]).status == "COMPLETED"
    assert (
        build_container(fixture.store)
        .get(cloud_bridge.RunCloudJob)
        .execute(spec["job_id"], config)["status"]
        == "ACK"
    )
    assert command("cloud-cancel", spec["job_id"])["cancel_effect"] == "ALREADY_TERMINAL"
    print(canonical(result), flush=True)
finally:
    fixture.doCleanups()
