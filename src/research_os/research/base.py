"""研究固有の定義（記録種別・CLIコマンド・Dailyで読む資料）の型。"""

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from research_os.domain.models.kinds import RecordKind
from research_os.domain.services.git_reader import IGitReader

# 研究固有の定義がないproject（汎用JSONの取り込みのみ）でも、Dailyの壁打ちで読む資料。
DEFAULT_DAILY_REFERENCES = (
    "AGENTS.md",
    "README.md",
    "research/tasks/README.md",
    "research/tasks/*.json",
)


@dataclass(frozen=True)
class StudyPorts:
    """研究固有の処理が使う外部接続。controllers が実装を詰めて渡す。"""

    git: IGitReader


@dataclass(frozen=True)
class StudyCommand:
    name: str
    help: str
    add_arguments: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace, StudyPorts], Any]
    # Trueのとき run は (spec, summary, blobs, snapshot) を返し、
    # 保存・登録直後の同期・終了コードの判定は import-results と同じ処理に任せる。
    imports_result: bool = False


@dataclass(frozen=True)
class Study:
    # Cloudflareの受付API（ALLOWED_PROJECTS）・Macの接続設定（projects）・Git内Taskと共通のID。
    project_id: str
    title: str
    # summary.kind → 記録種別。レポート本文・Notion項目・同期対象かどうかを定義する。
    kinds: Mapping[str, RecordKind] = field(default_factory=dict)
    # `researchctl study <project_id> <コマンド>` で呼び出す処理。
    commands: tuple[StudyCommand, ...] = ()
    # Slack Dailyの壁打ちで、Codexに最初に示す研究リポジトリ内の資料（相対パス・glob）。
    daily_references: tuple[str, ...] = DEFAULT_DAILY_REFERENCES
