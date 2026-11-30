"""researchctl の入口。サブコマンドは controllers/commands/ に機能ごとに置く。

各サブコマンドは `handler(store, args) -> result` を parser に登録し、
必要なら `exit_code(result) -> int` で終了コードの判定を差し替える。
"""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from research_os.controllers.commands import delivery, execution, nightly, records
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.sqlite.store import Store


def main(argv=None):
    args = build_parser().parse_args(argv)
    store = Store(args.state_dir)
    try:
        result = args.handler(store, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return args.exit_code(result)
    except (ResearchError, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


def build_parser():
    parser = argparse.ArgumentParser(prog="researchctl", description="Research OS：既存結果の記録")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("RESEARCH_OS_STATE_DIR", "~/.local/share/research-os")),
        help="Git管理外の保存先（既定: ~/.local/share/research-os）",
    )
    parser.set_defaults(exit_code=lambda result: 0)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="実行・通信せず実装状況と未設定項目を表示").set_defaults(
        handler=doctor
    )
    records.add_records(commands)
    delivery.add_delivery(commands)
    execution.add_execution(commands)
    nightly.add_nightly(commands)
    return parser


def doctor(store, args):
    return {
        "python": sys.version.split()[0],
        "state_dir": str(store.root),
        "historical_import": "available",
        "outbox": "配送台帳・Notion保存確認後のSlack通知に対応",
        "research_repository": "未設定",
        "notion": "HTTP同期対応・認証設定は接続時に確認",
        "slack": "Webhook送信対応・設定は送信時に確認",
        "github_publish": "未設定",
        "execution": "Docker実行対応。autonomy statusで有効化・実行履歴を確認",
        "approval_boundary": "自動実行は設定済み範囲と予算を確認。Agentと設定管理者の権限分離は保証しない",
        "background_analysis": "nightly runで明示起動。cloud-runで受付APIへ接続可能。cloud-pollとlaunchd設定生成に対応。常駐の有効化は別途必要",
        "external_writes": "明示送信・登録直後同期を設定した場合に有効",
    }
