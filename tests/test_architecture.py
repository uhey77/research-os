"""層の依存方向の検査。新しい違反を増やさず、既知の違反は段階的に減らす。"""

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "research_os"

# 各層が import してよい層。controllers とパッケージ直下（__main__）は制限しない。
ALLOWED = {
    "domain": {"domain"},
    "usecase": {"domain", "usecase", "research"},
    "infrastructures": {"domain", "infrastructures"},
    "research": {"domain", "research"},
}

# リファクタ段階1の時点で残っている違反（import する側 → される側）。
# 段階2（ドメインの切り出し）・段階3（外部接続のPort化）で減らし、最後に空にする。
KNOWN_VIOLATIONS = {
    ("domain.services.reports", "research"),
    ("research.multilingual_embedding_geometry.dcld_unit_comparison", "infrastructures.git.vcs"),
    ("usecase.daily.daily", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.daily.daily", "infrastructures.sqlite.outbox"),
    ("usecase.daily.daily_launchd", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.daily.daily_launchd", "infrastructures.launchd.launchd"),
    ("usecase.daily.daily_launchd", "infrastructures.slack.slack_api"),
    ("usecase.daily.daily_notion", "infrastructures.git.nightly_branch"),
    ("usecase.daily.daily_notion", "infrastructures.notion.notion_http"),
    ("usecase.daily.daily_notion", "infrastructures.sqlite.outbox"),
    ("usecase.daily.slack_daily", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.daily.slack_daily", "infrastructures.codex.codex_process"),
    ("usecase.daily.slack_daily", "infrastructures.config.settings"),
    ("usecase.daily.slack_daily", "infrastructures.files"),
    ("usecase.daily.slack_daily", "infrastructures.git.nightly_branch"),
    ("usecase.daily.slack_daily", "infrastructures.git.research_repo"),
    ("usecase.daily.slack_daily", "infrastructures.git.vcs"),
    ("usecase.daily.slack_daily", "infrastructures.slack.slack_api"),
    ("usecase.daily.slack_daily", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.delivery.sync", "infrastructures.files"),
    ("usecase.delivery.sync", "infrastructures.notion.notion_export"),
    ("usecase.delivery.sync", "infrastructures.notion.notion_http"),
    ("usecase.delivery.sync", "infrastructures.slack.slack"),
    ("usecase.delivery.sync", "infrastructures.sqlite.outbox"),
    ("usecase.experiments.autonomy", "infrastructures.docker.docker_runner"),
    ("usecase.experiments.autonomy", "infrastructures.files"),
    ("usecase.experiments.autonomy", "infrastructures.git.experiment_sources"),
    ("usecase.experiments.runner", "infrastructures.files"),
    ("usecase.experiments.runner", "infrastructures.git.experiment_sources"),
    ("usecase.nightly.cloud_bridge", "infrastructures.cloudflare.bridge_journal"),
    ("usecase.nightly.cloud_bridge", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.nightly.cloud_bridge", "infrastructures.config.settings"),
    ("usecase.nightly.cloud_bridge", "infrastructures.files"),
    ("usecase.nightly.cloud_bridge", "infrastructures.git.task_repository"),
    ("usecase.nightly.cloud_bridge", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.nightly.cloud_poll", "infrastructures.cloudflare.bridge_journal"),
    ("usecase.nightly.cloud_poll", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.nightly.cloud_poll", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.nightly.codex_runner", "infrastructures.codex.codex_process"),
    ("usecase.nightly.codex_runner", "infrastructures.files"),
    ("usecase.nightly.codex_runner", "infrastructures.git.nightly_branch"),
    ("usecase.nightly.codex_runner", "infrastructures.git.vcs"),
    ("usecase.nightly.codex_runner", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.nightly.intake", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.nightly.intake", "infrastructures.config.settings"),
    ("usecase.nightly.intake", "infrastructures.files"),
    ("usecase.nightly.intake", "infrastructures.git.task_repository"),
    ("usecase.nightly.nightly_launchd", "infrastructures.cloudflare.cloudflare_client"),
    ("usecase.nightly.nightly_launchd", "infrastructures.launchd.launchd"),
    ("usecase.records.backup", "infrastructures.files"),
    ("usecase.records.backup", "infrastructures.sqlite.nightly_jobs"),
    ("usecase.records.backup", "infrastructures.sqlite.outbox"),
    ("usecase.records.backup", "infrastructures.sqlite.schema"),
}
KNOWN_VIOLATIONS = {(f"research_os.{a}", f"research_os.{b}") for a, b in KNOWN_VIOLATIONS}


def module_name(path):
    parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if not node.module.startswith("research_os"):
                continue
            base = PACKAGE.parent.joinpath(*node.module.split("."))
            for alias in node.names:
                child = base / alias.name
                if child.with_suffix(".py").exists() or (child / "__init__.py").exists():
                    yield f"{node.module}.{alias.name}"
                else:
                    yield node.module


def layer(module):
    parts = module.split(".")
    return parts[1] if len(parts) > 2 or (len(parts) == 2 and parts[1] in ALLOWED) else None


def violations():
    found = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        source = module_name(path)
        allowed = ALLOWED.get(layer(source))
        if allowed is None:
            continue
        for target in imported_modules(path):
            if layer(target) not in allowed:
                found.add((source, target))
    return found


class ArchitectureTests(unittest.TestCase):
    def test_no_new_layer_violations(self):
        new = sorted(violations() - KNOWN_VIOLATIONS)
        self.assertEqual(new, [], "層の依存方向に反する import が増えました")

    def test_known_violations_are_still_present(self):
        # 直した違反は KNOWN_VIOLATIONS から消す（一覧を実態に合わせて縮めていく）
        fixed = sorted(KNOWN_VIOLATIONS - violations())
        self.assertEqual(fixed, [], "解消済みの違反が KNOWN_VIOLATIONS に残っています")

    def test_relative_imports_are_not_used(self):
        relative = [
            str(path.relative_to(PACKAGE))
            for path in PACKAGE.rglob("*.py")
            if any(
                isinstance(n, ast.ImportFrom) and n.level
                for n in ast.walk(ast.parse(path.read_text()))
            )
        ]
        self.assertEqual(relative, [])


if __name__ == "__main__":
    unittest.main()
