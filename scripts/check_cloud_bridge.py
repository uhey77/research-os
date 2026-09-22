"""Local Miniflare integration helper. Only a synthetic executable, never real Codex."""

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import test_nightly  # noqa: E402
from research_os import cloud_bridge, nightly_service, task_refs  # noqa: E402
from research_os.nightly_jobs import NightlyJobs  # noqa: E402
from research_os.validation import canonical  # noqa: E402
from test_cloud_bridge import install_task  # noqa: E402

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
    result = nightly_service.poll(
        fixture.store,
        config,
        executable=str(fixture.fake()),
        subscription_only_confirmed=True,
    )
    assert result["status"] == "ACK", result
    assert NightlyJobs(fixture.store).get(spec["job_id"])["status"] == "COMPLETED"
    assert cloud_bridge.run(fixture.store, spec["job_id"], config)["status"] == "ACK"
    print(canonical(result), flush=True)
finally:
    fixture.doCleanups()
