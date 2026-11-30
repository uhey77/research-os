"""研究リポジトリへのGit操作を一箇所に集約する。"""

import os
import subprocess

from research_os.domain.models.errors import ResearchError
from research_os.domain.services.git_reader import IGitReader


def environment():
    # Do not inherit API credentials, provider URLs, shell startup hooks or Git overrides.
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "CODEX_HOME", "TMPDIR", "LANG")
        if key in os.environ
    }
    env.update(
        {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    )
    return env


def git(repository, *args, timeout=30, error="Git操作に失敗しました"):
    """hook・置換オブジェクト・利用者設定を無効にして実行し、標準出力を返す。

    Codexが編集した作業領域にも使うため、リポジトリ側の設定でコマンドが
    起動されないようにする。失敗時は詳細を出さず `error` を返す。
    """
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=" + os.devnull,
                "--no-replace-objects",
                "-C",
                str(repository),
                *args,
            ],
            env=environment(),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResearchError(error) from exc
    if result.returncode:
        raise ResearchError(error)
    return result.stdout


def user_config(repository, key):
    """本人のGit設定（global含む）の値を読む。無い・読めない場合は空文字。

    vcs.gitは利用者設定を読まないため、commitの名義だけはここで取得して明示的に渡す。
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "config", "--get", key],
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            timeout=10,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return ""
    return result.stdout.decode(errors="replace").strip() if result.returncode == 0 else ""


def user_git(repository, *args, env=None, data=None, timeout=60, error="Git操作に失敗しました"):
    """本人の環境（SSH鍵・署名設定など）で実行する。hookは無効にする。"""
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repository), *args]
    try:
        result = subprocess.run(
            command,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
            input=data,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResearchError(error) from exc
    if result.returncode:
        raise ResearchError(error)
    return result.stdout.decode().strip()


class GitReader(IGitReader):
    def show(self, repository, object_name, *, timeout, error):
        return git(repository, "show", object_name, timeout=timeout, error=error)
