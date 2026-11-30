"""Explicit real-Docker smoke test. Synthetic data only; isolated state, no delivery."""

import argparse
import json
import os
import subprocess
from pathlib import Path

from research_os.controllers.container import build_container
from research_os.domain.models.validation import canonical, digest
from research_os.infrastructures.docker.docker_runner import docker
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.experiments.autonomy import ConfigureAutonomy, ExecuteExperiment

PROGRAM = """import json, os, socket
from pathlib import Path
assert "HARNESS_SECRET_SENTINEL" not in os.environ
assert not Path("/var/run/docker.sock").exists()
for name in ["/code/main.py", "/inputs/000000"]:
    try:
        Path(name).write_text("modified")
    except OSError:
        pass
    else:
        raise AssertionError("readonly mount is writable")
try:
    socket.create_connection(("1.1.1.1", 443), timeout=1)
except OSError:
    pass
else:
    raise AssertionError("external network is reachable")
assert Path("/inputs/000000").read_text() == "synthetic input"
Path("/output/metrics.json").write_text(json.dumps({"value": (2 + 4) / 2}))
print("synthetic isolation checks passed")
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(".research-os/autonomy-selftest-v2"))
    root = parser.parse_args().root.resolve()
    receipt = root / "result.json"
    if receipt.exists():
        print(receipt.read_text())
        return
    repo = root / "fixture"
    repo.mkdir(parents=True, exist_ok=True)
    atomic_write(repo / "main.py", PROGRAM.encode())
    atomic_write(repo / "uv.lock", b"# synthetic stdlib only\n")
    atomic_write(repo / "input.txt", b"synthetic input")

    def git(*args):
        return (
            subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL)
            .decode()
            .strip()
        )

    git("init")
    git("add", "main.py", "uv.lock", "input.txt")
    git(
        "-c",
        "user.name=Research OS test",
        "-c",
        "user.email=synthetic@example.invalid",
        "commit",
        "-m",
        "Synthetic offline harness fixture",
    )
    store = Store(root / "state")
    manifest = root / "inputs.json"
    atomic_write(
        manifest,
        canonical(
            {
                "files": [
                    {
                        "path": str(repo / "input.txt"),
                        "sha256": digest((repo / "input.txt").read_bytes()),
                    }
                ]
            }
        ).encode(),
    )
    image = json.loads(docker("image", "inspect", "python:3.13-slim"))[0]["Id"]
    container = build_container(store)
    container.get(ConfigureAutonomy).execute(
        repo, "research-os-selftest", image, 180, cpus=1, memory="512m"
    )
    spec = {
        "schema_version": 2,
        "project_id": "research-os-selftest",
        "experiment_id": "AUTONOMY-SMOKE-20260922",
        "revision": 1,
        "question": "【架空データ】自動起動・隔離・結果収集の動作確認。研究上の結果ではありません。",
        "repository": str(repo),
        "code_commit": git("rev-parse", "HEAD"),
        "environment_lock_path": "uv.lock",
        "environment_lock_sha256": digest((repo / "uv.lock").read_bytes()),
        "entrypoint": {"argv": ["python", "/code/main.py"]},
        "inputs": {"manifest": str(manifest), "manifest_sha256": digest(manifest.read_bytes())},
        "evaluation": {
            "metric": "synthetic_value",
            "unit": "test-only",
            "evaluator_revision": "synthetic-v1",
            "aggregation": "none",
        },
        "runs": [{"key": "synthetic", "parameters": {"synthetic": True}, "seed": 0}],
        "runner_profile": "local-cpu",
        "limits": {
            "max_parallel_runs": 1,
            "max_runs": 1,
            "max_elapsed_seconds": 60,
            "paid_api_budget_jpy": 0,
        },
        "network": {"experiment_access": False, "allowed_destinations": []},
        "analysis": {"enabled": False, "max_calls": 0},
        "experiment_retries": 0,
        "output_directory": str(
            store.root / "results/research-os-selftest/AUTONOMY-SMOKE-20260922/rev-1"
        ),
    }
    spec_path = root / "spec.json"
    atomic_write(spec_path, canonical(spec).encode())
    os.environ["HARNESS_SECRET_SENTINEL"] = "synthetic-not-a-secret"
    result = container.get(ExecuteExperiment).execute(spec_path)
    if result["status"] != "COMPLETED":
        raise RuntimeError("Synthetic run did not complete; inspect isolated state")
    atomic_write(receipt, canonical(result).encode())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
