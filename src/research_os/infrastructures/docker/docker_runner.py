"""Offline Docker worker. The host retains all delivery credentials."""

import json
import os
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, parse_json
from research_os.domain.services.container_runtime import IContainerRuntime
from research_os.infrastructures.files import atomic_write


def docker(*args):
    try:
        result = subprocess.run(["docker", *args], capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResearchError("Dockerに接続できません。実行中のコンテナを照合してください") from exc
    if result.returncode:
        raise ResearchError("Docker操作に失敗しました。Dockerの起動・イメージを確認してください")
    return (result.stdout + (result.stderr if args and args[0] == "logs" else b"")).decode(
        errors="replace"
    )


def image_id(image):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ResearchError("ローカルイメージの完全なsha256 IDが必要です。自動pullはしません")
    actual = json.loads(docker("image", "inspect", image))[0]["Id"]
    if actual != image:
        raise ResearchError("Dockerイメージが一致しません")
    return actual


class Container:
    def __init__(self, name, log_path):
        self.name, self.log_path = name, log_path
        self.identity = {"backend": "docker", "name": name}
        self.finished = False

    def poll(self):
        state = json.loads(docker("inspect", "--format", "{{json .State}}", self.name))
        if state["Running"]:
            return None
        if state["Status"] not in {"exited", "dead"}:
            raise ResearchError("コンテナの終了を確認できません")
        if not self.finished:
            # Docker's bounded log driver limits retained output.
            atomic_write(self.log_path, docker("logs", self.name).encode())
            self.finished = True
        return state["ExitCode"]

    def stop(self):
        docker("kill", self.name)  # Stop the complete container, including descendants.


class DockerAdapter:
    def __init__(self, policy, fingerprint, deadline):
        self.policy, self.fingerprint, self.deadline = policy, fingerprint, deadline

    def authorize(self, fingerprint, spec):
        if fingerprint != self.fingerprint or time.time() >= self.deadline:
            raise ResearchError("実行仕様または予約時間が一致しません")
        if str(Path(spec["repository"]).resolve()) != self.policy["repository"]:
            raise ResearchError("許可された研究リポジトリではありません")
        if spec["project_id"] != self.policy["project_id"]:
            raise ResearchError("許可された研究プロジェクトではありません")
        image_id(self.policy["image"])

    def spawn(self, spec, run, workspace):
        atomic_write(workspace / "runtime-policy.json", canonical(self.policy).encode())
        remaining = int(self.deadline - time.time()) - 5
        if remaining < 1:
            raise ResearchError("実行時間の残りがありません")
        output = workspace / "output" / run["key"]
        output.mkdir()
        request = workspace / (run["key"] + ".json")
        atomic_write(request, canonical(run).encode())
        name = "research-os-" + uuid4().hex
        args = [
            "create",
            "--name",
            name,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            self.policy["memory"],
            "--cpus",
            str(self.policy["cpus"]),
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=67108864",
            "--log-driver",
            "local",
            "--log-opt",
            "max-size=4m",
            "--log-opt",
            "max-file=1",
            "--log-opt",
            "compress=false",
            "--ulimit",
            "fsize=67108864:67108864",
            "--workdir",
            "/code",
            "--env",
            "HOME=/tmp",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "RESEARCH_RUN=/run.json",
            "--env",
            "RESEARCH_INPUTS=/inputs",
            "--env",
            "RESEARCH_OUTPUT=/output",
            "--env",
            "PYTHONPATH=/code/src",
        ]
        for source, target, readonly in [
            (workspace / "code", "/code", True),
            (workspace / "inputs", "/inputs", True),
            (workspace / "inputs.json", "/inputs.json", True),
            (request, "/run.json", True),
            (output, "/output", False),
        ]:
            if "," in str(source):
                raise ResearchError("Dockerマウントのパスにカンマは使用できません")
            args += [
                "--mount",
                f"type=bind,src={source},dst={target}" + (",readonly" if readonly else ""),
            ]
        # timeout remains active inside the container even if the host controller exits.
        args += [
            "--entrypoint",
            "/usr/bin/timeout",
            self.policy["image"],
            "--signal=TERM",
            "--kill-after=5",
            "--",
            str(remaining),
            *spec["entrypoint"]["argv"],
        ]
        # Persist the name before create/start; an uncertain launch is never retried.
        atomic_write(
            workspace / (run["key"] + ".container.json"), canonical({"name": name}).encode()
        )
        docker(*args)
        docker("start", name)
        return Container(name, workspace / (run["key"] + ".log"))


class DockerRuntime(IContainerRuntime):
    # テストが docker_runner.docker・image_id を差し替えるため、モジュールの関数を呼ぶ
    def image_id(self, image):
        return image_id(image)

    def adapter(self, policy, fingerprint, deadline):
        return DockerAdapter(policy, fingerprint, deadline)

    def inspect(self, name):
        return parse_json(docker("inspect", "--format", "{{json .State}}", name))

    def logs(self, name):
        return docker("logs", name)
