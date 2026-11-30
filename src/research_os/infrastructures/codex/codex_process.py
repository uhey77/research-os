import os
import signal
import subprocess
import sys
from pathlib import Path

from research_os.domain.models import settings
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.spec import remaining_timeout
from research_os.domain.models.settings import CodexSettings
from research_os.domain.models.validation import parse_json
from research_os.domain.services.codex_process import ICodexProcess
from research_os.infrastructures.git import vcs

MAX_LOG_BYTES = 32 * 1024 * 1024


FINAL_FIELDS = ("findings", "next_actions", "limitations", "tests", "experiment_specs")


FINAL_SCHEMA = {
    "type": "object",
    "properties": {
        key: {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 2000},
            "minItems": 1 if key in {"findings", "next_actions", "limitations"} else 0,
            "maxItems": 10,
        }
        for key in FINAL_FIELDS
    },
    "required": list(FINAL_FIELDS),
    "additionalProperties": False,
}


def model_settings(value):
    """Codexのモデル・推論レベルを型へ変換する。未指定ならNone（Codex CLIの既定値を使う）。"""
    if value is None or isinstance(value, CodexSettings):
        return value
    return settings.parse(CodexSettings, value, "Codexの指定")


def model_arguments(model):
    # 利用者のconfig.tomlは読まないため、使うモデルはここで明示する。
    if not model:
        return []
    return [
        "-c",
        f'model="{model.model}"',
        "-c",
        f'model_reasoning_effort="{model.reasoning_effort}"',
    ]


def command(executable, workspace, directory, model=None, final="final.json"):
    return [
        str(executable),
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--sandbox",
        "workspace-write",
        "--json",
        "--color",
        "never",
        "-c",
        'model_provider="openai"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'approval_policy="never"',
        "-c",
        "agents.enabled=false",
        "-c",
        "allow_login_shell=false",
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-c",
        "sandbox_workspace_write.exclude_tmpdir_env_var=true",
        "-c",
        "sandbox_workspace_write.exclude_slash_tmp=true",
        *model_arguments(model_settings(model)),
        "--cd",
        str(workspace),
        "--output-schema",
        str(directory / "output-schema.json"),
        "--output-last-message",
        str(directory / final),
        "-",
    ]


def preflight(executable, directory, deadline):
    # 版によってはアカウント情報を含むため、状態は保存しない。
    result = subprocess.run(
        [str(executable), "-c", 'forced_login_method="chatgpt"', "login", "status"],
        env=vcs.environment(),
        cwd=directory,
        capture_output=True,
        timeout=remaining_timeout(deadline, 15),
    )
    status = (result.stdout + result.stderr).decode(errors="replace").lower()
    if result.returncode or "logged in using chatgpt" not in status:
        raise ResearchError("ChatGPT認証を確認できません。再認証後に手動で照合してください")
    help_result = subprocess.run(
        [str(executable), "exec", "--help"],
        env=vcs.environment(),
        cwd=directory,
        capture_output=True,
        timeout=remaining_timeout(deadline, 15),
    )
    if help_result.returncode or any(
        flag not in help_result.stdout
        for flag in (b"--ignore-user-config", b"--ignore-rules", b"--output-schema")
    ):
        raise ResearchError("このCodex CLIは必要な起動オプションに未対応です")


def stop_group(process):
    # 親が終了した後に残った子プロセスも止める。記録から復元したPIDは使わない。
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=3)


def read_final(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
        raise ResearchError("Codex最終出力がないか、上限を超えています")
    result = parse_json(path.read_bytes())
    if set(result) != set(FINAL_FIELDS):
        raise ResearchError("Codex最終出力の項目が不正です")
    for key, values in result.items():
        if (
            not isinstance(values, list)
            or len(values) > 10
            or any(not isinstance(v, str) or not v.strip() or len(v) > 2000 for v in values)
        ):
            raise ResearchError("Codex最終出力は各10件以内・2000文字以内の文字列配列です")
        if key in {"findings", "next_actions", "limitations"} and not values:
            raise ResearchError("Dailyの考察・次の作業・限界を空欄にできません")
    return result


def keep_awake():
    """夜間ジョブの間、Macがアイドルで眠らないようにする。

    2026-09-29と10-02の夜は、Macが眠ったままCodexが進まず、クラウドとの生存確認が切れて停止した。
    -wで本プロセスの終了時にも止まる。-sはAC電源の場合だけ効き、バッテリー駆動で蓋を閉じた
    ときのスリープは防げない。macOS以外やcaffeinateが無い環境では何もしない。
    """
    executable = Path("/usr/bin/caffeinate")
    if sys.platform != "darwin" or not executable.exists():
        return None
    return subprocess.Popen(
        [str(executable), "-i", "-s", "-m", "-w", str(os.getpid())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def log_limit_exceeded(logs):
    return sum(path.stat().st_size for path in logs) > MAX_LOG_BYTES


def stop_keep_awake(awake):
    awake.terminate()
    try:
        awake.wait(timeout=3)
    except subprocess.TimeoutExpired:
        awake.kill()


def chat_command(executable, repository, directory, model=None):
    """Slack Dailyの壁打ち用。読み取り専用で、最終応答を directory/final.json に書かせる。"""
    return [
        str(executable),
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "--json",
        "--color",
        "never",
        "-c",
        'model_provider="openai"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'approval_policy="never"',
        "-c",
        "agents.enabled=false",
        "-c",
        "allow_login_shell=false",
        *model_arguments(model_settings(model)),
        "--cd",
        str(repository),
        "--output-schema",
        str(directory / "output-schema.json"),
        "--output-last-message",
        str(directory / "final.json"),
        "-",
    ]


class CodexProcess(ICodexProcess):
    def settings(self, value):
        return model_settings(value)

    def final_schema(self):
        return FINAL_SCHEMA

    def preflight(self, executable, directory, deadline):
        preflight(executable, directory, deadline)

    def start(self, executable, workspace, directory, model, *, final, stdin, stdout, stderr):
        return subprocess.Popen(
            command(executable, workspace, directory, model, final=final),
            env=vcs.environment(),
            cwd=workspace,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )

    def start_chat(self, executable, repository, directory, model, *, stdin, stdout, stderr):
        return subprocess.Popen(
            chat_command(executable, repository, directory, model),
            env=vcs.environment(),
            cwd=repository,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )

    def stop(self, process):
        try:
            stop_group(process)
        except subprocess.TimeoutExpired as exc:
            raise ResearchError("Codexのプロセスが止まりません") from exc

    def log_limit_exceeded(self, logs):
        return log_limit_exceeded(logs)

    def keep_awake(self):
        return keep_awake()

    def stop_keep_awake(self, awake):
        stop_keep_awake(awake)

    def read_final(self, path):
        return read_final(path)
