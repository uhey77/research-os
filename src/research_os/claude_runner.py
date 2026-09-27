"""Slackの壁打ちをClaude Code（`claude -p`）で行うための起動・検査。

- Claudeのサブスクリプション（claude.aiログイン）の利用枠で動かす。APIキー・API課金は使わない。
  起動前に `claude auth status` でclaude.aiログインを確かめ、起動後も `apiKeySource` が
  `none` でなければ応答を使わない。
- 読み取り専用：使えるツールはRead・Grep・Globだけ。書き込み・シェル・外部通信のツールは
  渡さない。`--restricted` で利用者・研究リポジトリの設定ファイル（hookなど）を読まず、
  ファイルの読み取りも研究リポジトリと `--add-dir` で渡したディレクトリに限る。
"""

import json
import os
import pwd
import re
import subprocess
from pathlib import Path

from . import vcs
from .validation import ResearchError

# Claude Codeの `--effort` が受け付ける推論レベル。
REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")
TOOLS = "Read,Grep,Glob"


def model_settings(value):
    """接続設定で指定したモデル・推論レベルを検査する。Codexと同じ2項目の形にそろえる。"""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"model", "reasoning_effort"}:
        raise ResearchError("Claudeの指定はmodelとreasoning_effortの2項目です")
    if not isinstance(value["model"], str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9.-]{0,63}", value["model"]
    ):
        raise ResearchError("Claudeのモデル名が不正です")
    if value["reasoning_effort"] not in REASONING_EFFORTS:
        raise ResearchError("reasoning_effortは" + "・".join(REASONING_EFFORTS) + "のいずれかです")
    return {"model": value["model"], "reasoning_effort": value["reasoning_effort"]}


def environment():
    # API資格情報・プロバイダURLは引き継がない（vcs.environment）。claude.aiログインは
    # キーチェーンから読むため、利用者名だけ足す（launchd配下ではUSERがないことがある）。
    return {**vcs.environment(), "USER": pwd.getpwuid(os.getuid()).pw_name}


def command(executable, schema, settings, add_dirs=()):
    settings = model_settings(settings)
    return [
        str(executable),
        "-p",
        "--restricted",
        "--tools",
        TOOLS,
        *[arg for directory in add_dirs for arg in ("--add-dir", str(directory))],
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--no-session-persistence",
        "--disable-slash-commands",
        *(
            ["--model", settings["model"], "--effort", settings["reasoning_effort"]]
            if settings
            else []
        ),
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
    ]


def check_login(executable):
    """claude.aiログイン（サブスクリプション）で動くことを、モデルを呼ばずに確かめる。"""
    try:
        result = subprocess.run(
            [str(executable), "auth", "status"],
            env=environment(),
            capture_output=True,
            timeout=30,
            check=False,
        )
        status = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise ResearchError("Claudeのログイン状態を確認できませんでした") from exc
    if not isinstance(status, dict) or status.get("loggedIn") is not True:
        raise ResearchError("Claudeにログインしていません。`claude` で /login してください")
    if status.get("authMethod") != "claude.ai":
        raise ResearchError(
            "Claudeがclaude.aiログイン以外で認証しています（API課金を避けるため中止）"
        )


def activity(event):
    """Claudeのイベントから、Slackに見せる短い途中経過を作る。該当しなければNone。"""
    if event.get("type") != "assistant":
        return None
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    for block in reversed(content if isinstance(content, list) else []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use":
            arguments = block.get("input") if isinstance(block.get("input"), dict) else {}
            if block.get("name") == "Read" and arguments.get("file_path"):
                return "読んでいます：" + Path(str(arguments["file_path"])).name
            if block.get("name") in {"Grep", "Glob"}:
                return "リポジトリを調べています…"
            return None
        if block.get("type") == "text":
            text = " ".join(str(block.get("text", "")).split())
            return text or None
    return None


def final_reply(events):
    """イベント列から構造化された最終応答を取り出す。サブスクリプション以外の実行は拒否する。"""
    source, result = None, None
    with Path(events).open("rb") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                source = event.get("apiKeySource")
            elif event.get("type") == "result":
                result = event
    if source != "none":
        raise ResearchError("Claudeがサブスクリプション以外の認証で動きました。応答を破棄します")
    if not result or result.get("is_error") or result.get("subtype") != "success":
        raise ResearchError("Claudeの応答に失敗しました。ログイン・利用枠を確認してください")
    if not isinstance(result.get("structured_output"), dict):
        raise ResearchError("Claudeの応答形式が不正です")
    return result["structured_output"]
