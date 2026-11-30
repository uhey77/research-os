"""常駐処理（夜間実行・Slack Daily）のLaunchAgent plistを生成する。インストールはしない。"""

import os
import plistlib
import shutil
import sys
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.files import atomic_write

# launchdは利用者のシェル設定を読まないため、実行に必要な場所だけを明示する。
SYSTEM_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


def trusted_codex(executable):
    """PATHから解決したCodexの絶対パス。plistには解決後のパスを書く。"""
    codex = shutil.which(str(executable))
    if not codex:
        raise ResearchError("信頼するCodex実行ファイルを--codexで指定してください")
    return codex


def absolute(*paths):
    return tuple(Path(p).expanduser().absolute() for p in paths)


def write_plist(store, output, *, label, module, arguments, codex, log_name, schedule):
    """`python -m <module> --state-dir <store> <arguments>` を起動するplistを書く。

    `schedule` は起動条件（StartInterval、KeepAlive等）。既存のplistは上書きしない。
    """
    if output.exists():
        raise ResearchError("既存plistは上書きしません。別の出力先を指定してください")
    python = str(Path(sys.executable).absolute())  # virtualenvのsymlinkを保つ。
    logs = store.root / "service-logs"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    plist = {
        "Label": label,
        "ProgramArguments": [python, "-m", module, "--state-dir", str(store.root), *arguments],
        "WorkingDirectory": str(store.root),
        "RunAtLoad": True,
        **schedule,
        "ProcessType": "Background",
        "ExitTimeOut": 30,
        "Umask": 0o077,
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            "PATH": os.pathsep.join(
                dict.fromkeys([str(Path(codex).parent), str(Path(python).parent), *SYSTEM_PATH])
            ),
        },
        "StandardOutPath": str(logs / f"{log_name}.out.log"),
        "StandardErrorPath": str(logs / f"{log_name}.err.log"),
    }
    atomic_write(output, plistlib.dumps(plist))
    return {"status": "GENERATED", "plist": str(output), "label": label, "installed": False}
