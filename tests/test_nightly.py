import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from ledgers import NightlyJobs
from research_os.controllers.cli import main
from research_os.controllers.container import build_container
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job import branch as nightly_job_branch
from research_os.domain.models.nightly_job.spec import validate
from research_os.domain.models.record_import import load_import
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.reports import render_report
from research_os.infrastructures.codex import codex_process
from research_os.infrastructures.git import nightly_branch, vcs
from research_os.infrastructures.git.nightly_branch import GitNightlyBranch
from research_os.infrastructures.notion.notion_http import report_blocks, shape
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.delivery.export_to_notion import ExportToNotion
from research_os.usecase.delivery.sync import SyncAfterImport
from research_os.usecase.experiments.autonomy import ExecuteExperiment
from research_os.usecase.experiments.runner import Coordinator
from research_os.usecase.nightly import codex_runner

FAKE = r"""
import json, os, pathlib, sys, time
mode = pathlib.Path(__file__).stem
if "login" in sys.argv:
    print("Logged in using API key" if mode == "api" else "Logged in using ChatGPT", file=sys.stderr)
    sys.exit(0)
if "--help" in sys.argv:
    print("--ignore-user-config --ignore-rules --output-schema")
    sys.exit(0)
work = pathlib.Path.cwd()
args = sys.argv
final = pathlib.Path(args[args.index("--output-last-message") + 1])
prompt = sys.stdin.read()
task = json.loads(prompt.splitlines()[-1])
if "実験結果の記録だけを行ってください" in prompt:
    if mode == "experiment_badwriteup":
        print(json.dumps({"type": "turn.failed", "error": {"message": "synthetic writeup failure"}}))
        sys.exit(2)
    (work / "experiments/logbook").mkdir(parents=True, exist_ok=True)
    (work / "experiments/logbook/writeup.md").write_text("合成実験のメモ\n")
    final.write_text(json.dumps({"findings": ["実験後の考察"], "next_actions": ["次の実験"], "limitations": ["合成結果"], "tests": ["数値照合"], "experiment_specs": []}))
    print(json.dumps({"type": "turn.completed"}))
    sys.exit(0)
if mode == "clean":
    final.write_text(json.dumps({"findings": ["変更なし"], "next_actions": ["なし"], "limitations": ["なし"], "tests": [], "experiment_specs": []}))
    print(json.dumps({"type": "turn.completed"}))
    sys.exit(0)
files = sorted(str(p.relative_to(work)) for p in work.rglob("*") if ".git" not in p.parts)
(work / "received.json").write_text(json.dumps({"args": args, "prompt": prompt, "keys": sorted(os.environ), "files": files}))
print(json.dumps({"type": "thread.started", "thread_id": "fake"}), flush=True)
if mode == "slow":
    time.sleep(30)
if mode == "quota":
    print(json.dumps({"type": "turn.failed", "error": {"code": "usage_limit_reached"}}))
    sys.exit(1)
if mode == "bad":
    print("this is not json")
    sys.exit(0)
if mode == "failure":
    print(json.dumps({"type": "turn.failed", "error": {"message": "synthetic failure"}}))
    sys.exit(2)
if mode == "missing":
    print(json.dumps({"type": "turn.completed"}))
    sys.exit(0)
(work / "tracked.txt").write_text("synthetic change\n")
(work / "experiments/reports/nightly").mkdir(parents=True, exist_ok=True)
(work / "experiments/reports/nightly" / (task["job_id"] + ".html")).write_text("<html>夜間レポート</html>")
final.write_text(json.dumps({"findings": ["架空データの検証"], "next_actions": ["本人が差分を確認"], "limitations": ["実研究ではない"], "tests": ["模擬Codex実行のみ"], "experiment_specs": ["experiment.json"] if mode.startswith("experiment") else []}))
if mode.startswith("experiment"):
    commit = {"experiment_head": "NIGHTLY_HEAD", "experiment_wrongcommit": "0" * 40}.get(mode, task["code_commit"])
    (work / "experiment.json").write_text(json.dumps({"repository": str(work), "project_id": task["project_id"], "code_commit": commit}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
"""


class NightlyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "source with spaces"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "tracked.txt").write_text("original\n")
        self.git("add", "tracked.txt")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "synthetic",
        )
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.store = Store(self.root / "state")
        self.jobs = NightlyJobs(self.store)
        start = datetime.now(UTC) - timedelta(seconds=10)
        self.spec: dict[str, Any] = {
            "schema_version": 1,
            "job_id": "night-001",
            "project_id": "synthetic",
            "scheduled_date": start.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat(),
            "kind": "nightly",
            "task_id": "task-001",
            "task_revision": 1,
            "objective": "合成Taskの実装検証 $(touch SHOULD_NOT_EXIST)",
            "rationale": "研究処理・外部送信なし",
            "acceptance_criteria": "差分を記録する",
            "not_before": start.isoformat(),
            "deadline": (start + timedelta(hours=1)).isoformat(),
            "weekly": False,
            "repository": str(self.repo),
            "code_commit": self.commit,
        }
        self.spec_file = self.root / "job.json"
        self.save_spec()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args],
            stderr=subprocess.DEVNULL,
            env=vcs.environment(),
        ).decode()

    def save_spec(self):
        self.spec_file.write_text(canonical(self.spec))

    def fake(self, mode="ok"):
        executable = self.root / mode
        executable.write_text(f"#!{sys.executable}\n" + FAKE)
        executable.chmod(0o700)
        return executable

    def run_job(self, mode="ok", **kwargs):
        self.jobs.register(self.spec_file)
        return (
            build_container(self.store)
            .get(codex_runner.RunNightlyJob)
            .execute(
                self.spec["job_id"],
                executable=self.fake(mode),
                subscription_only_confirmed=True,
                **kwargs,
            )
        )

    def test_contract_requires_timezone_and_fixed_commit(self):
        for changes in (
            {"deadline": "2026-10-01T08:00:00"},
            {"code_commit": "HEAD"},
            {"task_revision": True},
            {"weekly": 1},
            {"extra": "unknown"},
            {"schema_version": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(ResearchError):
                validate({**self.spec, **changes})

    def test_registration_idempotency_and_nightly_slot(self):
        first = self.jobs.register(self.spec_file)
        self.assertEqual(first, self.jobs.register(self.spec_file))
        self.spec["job_id"] = "another-id"
        self.save_spec()
        with self.assertRaises(ResearchError):
            self.jobs.register(self.spec_file)

    def test_revision_is_explicit_and_cannot_change_running_task(self):
        self.jobs.register(self.spec_file)
        self.spec["task_revision"] = 2
        self.spec["objective"] = "訂正した指示"
        self.save_spec()
        self.assertEqual(self.jobs.revise(self.spec_file)["spec"]["task_revision"], 2)
        self.jobs.claim(self.spec["job_id"])
        self.spec["task_revision"] = 3
        self.save_spec()
        with self.assertRaises(ResearchError):
            self.jobs.revise(self.spec_file)

    def test_concurrent_claim_only_one_owner(self):
        self.jobs.register(self.spec_file)

        def claim():
            try:
                return NightlyJobs(self.store).claim(self.spec["job_id"])["attempt_token"]
            except ResearchError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(sum(r is not None for r in results), 1)

    def test_future_job_cannot_run_and_expired_job_is_held(self):
        self.jobs.register(self.spec_file)
        early = NightlyJobs(
            self.store,
            clock=lambda: datetime.fromisoformat(self.spec["not_before"]).timestamp() - 1,
        )
        with self.assertRaises(ResearchError):
            early.claim(self.spec["job_id"])
        late = NightlyJobs(
            self.store, clock=lambda: datetime.fromisoformat(self.spec["deadline"]).timestamp() + 1
        )
        self.assertEqual(late.claim(self.spec["job_id"])["status"], "HELD")

    def test_cancel_waiting_never_spawns(self):
        self.jobs.register(self.spec_file)
        self.assertEqual(self.jobs.cancel(self.spec["job_id"])["status"], "CANCELLED")
        with (
            patch.object(codex_process.subprocess, "Popen") as spawn,
            self.assertRaises(ResearchError),
        ):
            build_container(self.store).get(codex_runner.RunNightlyJob).execute(
                self.spec["job_id"], subscription_only_confirmed=True
            )
        spawn.assert_not_called()

    def test_recovery_fences_old_owner_and_blocks_other_jobs(self):
        self.jobs.register(self.spec_file)
        claimed = self.jobs.claim(self.spec["job_id"])
        late = NightlyJobs(self.store, clock=lambda: time.time() + 120)
        self.assertEqual(late.recover()[0]["status"], "UNKNOWN")
        with self.assertRaises(ResearchError):
            self.jobs.update(self.spec["job_id"], claimed["attempt_token"], "RUNNING", "stale")
        self.spec.update(job_id="other", project_id="other-project")
        self.save_spec()
        self.jobs.register(self.spec_file)
        with self.assertRaises(ResearchError):
            self.jobs.claim("other")
        self.jobs.resolve("night-001", "模擬プロセスは未起動。Docker実験なし、ログ照合済み")
        self.assertEqual(self.jobs.claim("other")["status"], "CLAIMED")

    def test_wrong_token_cannot_complete(self):
        self.jobs.register(self.spec_file)
        self.jobs.claim(self.spec["job_id"])
        with self.assertRaises(ResearchError):
            self.jobs.update(self.spec["job_id"], "old-token", "RUNNING", "stale")

    def test_credit_confirmation_required_before_claim(self):
        self.jobs.register(self.spec_file)
        with self.assertRaises(ResearchError):
            build_container(self.store).get(codex_runner.RunNightlyJob).execute(
                self.spec["job_id"], executable=self.fake()
            )
        self.assertEqual(self.jobs.get(self.spec["job_id"])["status"], "PENDING")

    def branch(self):
        return nightly_job_branch.branch_name(self.spec["job_id"])

    def test_dirty_tracked_work_is_held_before_codex(self):
        (self.repo / "tracked.txt").write_text("user's uncommitted work\n")
        original = self.git("symbolic-ref", "HEAD").strip()
        result = self.run_job()
        self.assertEqual(result["status"], "HELD", result)
        self.assertIn("未commitの変更", result["detail"])
        self.assertNotIn("pid", result["result"])
        self.assertEqual((self.repo / "tracked.txt").read_text(), "user's uncommitted work\n")
        self.assertEqual(self.git("symbolic-ref", "HEAD").strip(), original)
        self.assertEqual(self.git("branch", "--list", self.branch()).strip(), "")

    def test_real_subprocess_success_commits_on_nightly_branch(self):
        # 本人のuntrackedファイルとGit管理外のデータは、そのまま見えてそのまま残る。
        (self.repo / "notes.md").write_text("本人のメモ\n")
        (self.repo / ".git/info/exclude").write_text("data/\n")
        (self.repo / "data").mkdir()
        (self.repo / "data/input.csv").write_text("x\n1\n")
        self.git("config", "user.name", "本人")
        original = self.git("symbolic-ref", "HEAD").strip()
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "synthetic-secret",
                "CODEX_API_KEY": "synthetic-secret",
                "BASH_ENV": "forbidden",
                "OPENAI_BASE_URL": "https://example.invalid",
            },
        ):
            result = self.run_job()
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertEqual(result["result"]["branch"], self.branch())
        # 研究リポジトリは元のブランチ・内容に戻り、本人のファイルは残る。
        self.assertEqual(self.git("symbolic-ref", "HEAD").strip(), original)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.commit)
        self.assertEqual((self.repo / "tracked.txt").read_text(), "original\n")
        self.assertEqual((self.repo / "notes.md").read_text(), "本人のメモ\n")
        self.assertEqual((self.repo / "data/input.csv").read_text(), "x\n1\n")
        self.assertEqual(self.git("status", "--porcelain").strip(), "?? notes.md")
        # 夜間の変更は登録commitの上に1件積んだ夜間用ブランチにある。
        branch = self.branch()
        self.assertEqual(self.git("rev-parse", branch + "^").strip(), self.commit)
        self.assertEqual(self.git("log", "-1", "--format=%an", branch).strip(), "本人")
        self.assertEqual(
            self.git("diff", "--name-only", self.commit, branch).split(),
            ["experiments/reports/nightly/night-001.html", "received.json", "tracked.txt"],
        )
        received = json.loads(self.git("show", branch + ":received.json"))
        self.assertIn("data/input.csv", received["files"])
        self.assertIn("notes.md", received["files"])
        self.assertIn(self.spec["objective"], received["prompt"])
        self.assertIn(branch, received["prompt"])
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "BASH_ENV"):
            self.assertNotIn(key, received["keys"])
        self.assertIn('forced_login_method="chatgpt"', received["args"])
        self.assertIn('approval_policy="never"', received["args"])
        self.assertIn(str(self.repo), received["args"])
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", received["args"])
        directory = Path(result["result"]["directory"])
        patch_text = (directory / "changes.patch").read_text()
        self.assertIn("synthetic change", patch_text)
        self.assertNotIn("diff --git a/notes.md", patch_text)
        self.assertIn("received.json", (directory / "worktree-status.txt").read_text())
        self.assertEqual(
            nightly_branch.saved_report(directory).read_text(), "<html>夜間レポート</html>"
        )
        self.assertFalse((self.repo / "SHOULD_NOT_EXIST").exists())

    def test_no_changes_leave_no_nightly_branch(self):
        result = self.run_job("clean")
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertEqual(self.git("branch", "--list", self.branch()).strip(), "")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.commit)

    def test_existing_nightly_branch_is_held_before_codex(self):
        self.git("branch", nightly_job_branch.branch_name(self.spec["job_id"]))
        result = self.run_job()
        self.assertEqual(result["status"], "HELD", result)
        self.assertNotIn("pid", result["result"])

    def test_commit_only_on_remote_tracking_branch_is_checked_out(self):
        # Slack Dailyは origin/main へpushするため、ローカルブランチに無いcommitも指定される
        (self.repo / "tracked.txt").write_text("pushed task\n")
        self.git("add", "tracked.txt")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "pushed",
        )
        pushed = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/remotes/origin/main", pushed)
        self.git("reset", "-q", "--hard", self.commit)
        self.spec["code_commit"] = pushed
        self.save_spec()
        result = self.run_job()
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertEqual(self.git("rev-parse", self.branch() + "^").strip(), pushed)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.commit)

    def test_api_auth_is_held_without_exec(self):
        result = self.run_job("api")
        self.assertEqual(result["status"], "HELD")
        self.assertNotIn("pid", result["result"])

    def test_quota_is_held_and_no_automatic_retry(self):
        result = self.run_job("quota")
        self.assertEqual(result["status"], "HELD", result)
        with self.assertRaises(ResearchError):
            self.jobs.claim(self.spec["job_id"])

    def test_error_exit_failed(self):
        self.assertEqual(self.run_job("failure")["status"], "FAILED")

    def test_malformed_and_missing_output_never_succeed(self):
        result = self.run_job("bad")
        self.assertEqual(result["status"], "UNKNOWN")
        self.jobs.resolve(self.spec["job_id"], "模擬Codex停止済み、実験なし")
        self.spec.update(job_id="next", project_id="next-project")
        self.save_spec()
        self.assertEqual(self.run_job("missing")["status"], "UNKNOWN")

    def test_cancel_running_process(self):
        self.jobs.register(self.spec_file)
        executable = self.fake("slow")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                build_container(self.store).get(codex_runner.RunNightlyJob).execute,
                self.spec["job_id"],
                executable=executable,
                subscription_only_confirmed=True,
            )
            limit = time.monotonic() + 10
            while (
                "pid" not in self.jobs.get(self.spec["job_id"])["result"]
                and time.monotonic() < limit
            ):
                time.sleep(0.02)
            self.assertIn("pid", self.jobs.get(self.spec["job_id"])["result"])
            self.jobs.cancel(self.spec["job_id"])
            result = future.result(timeout=10)
        self.assertEqual(result["status"], "CANCELLED", result)
        self.assertIsNotNone(result["result"]["exit_code"])
        directory = Path(result["result"]["directory"])
        self.assertTrue((directory / "changes.patch").exists())
        self.assertTrue((directory / "worktree-status.txt").exists())
        # 停止しても途中の変更を夜間用ブランチへ残し、元のブランチへ戻す。
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.commit)
        self.assertIn("received.json", self.git("ls-tree", "--name-only", self.branch()))

    def test_deadline_stops_process(self):
        self.spec["deadline"] = (datetime.now(UTC) + timedelta(seconds=2)).isoformat()
        self.save_spec()
        result = self.run_job("slow")
        self.assertEqual(result["status"], "CANCELLED", result)

    def test_report_local_and_idempotent(self):
        self.run_job()
        result = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"]),
            result,
        )
        record = self.store.records()[0]
        self.assertEqual(record["record_type"], "DAILY")
        self.assertTrue(any("夜間ジョブ" in o for o in record["summary"]["observations"]))
        self.assertEqual(len(self.store.records()), 1)

    def test_proposed_experiment_is_not_launched_by_default(self):
        with patch.object(ExecuteExperiment, "execute") as execute:
            result = self.run_job("experiment")
        execute.assert_not_called()
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertIn("未実行", result["result"]["brief"]["limitations"][-1])

    def test_experiment_links_and_controller_cancellation_callback(self):
        def execute(path, **options):
            self.assertEqual(options["workspace_origin"], str(self.repo))
            self.assertFalse(options["cancelled"]())
            self.assertGreater(options["job_deadline"], time.time())
            # 実験の後に結果をまとめる時間を、夜間期限の手前に残す。
            self.assertLessEqual(
                options["job_deadline"],
                datetime.fromisoformat(self.spec["deadline"]).timestamp()
                - codex_runner.WRITEUP_RESERVE_SECONDS,
            )
            self.assertEqual(path.name, "00-experiment.json")
            in_progress = self.jobs.get(self.spec["job_id"])
            self.assertEqual(in_progress["result"]["experiments"][0]["status"], "STARTING")
            return {"status": "COMPLETED", "attempt_id": "synthetic-attempt"}

        with patch.object(ExecuteExperiment, "execute", side_effect=execute):
            result = self.run_job("experiment", run_experiments=True)
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertEqual(result["result"]["experiments"][0]["attempt_id"], "synthetic-attempt")

    def test_experiment_uses_tonight_commit_and_is_written_up(self):
        seen = {}

        def execute(path, **options):
            spec = json.loads(path.read_text())
            seen["commit"] = spec["code_commit"]
            # 実験の時点で、今夜の実装が夜間用ブランチへcommitされている。
            self.assertEqual(self.git("rev-parse", "HEAD").strip(), spec["code_commit"])
            self.assertEqual(
                self.git("show", spec["code_commit"] + ":tracked.txt"), "synthetic change\n"
            )
            return {"status": "COMPLETED", "attempt_id": "synthetic-attempt"}

        with patch.object(ExecuteExperiment, "execute", side_effect=execute):
            result = self.run_job("experiment_head", run_experiments=True)
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertEqual(result["result"]["head_commit"], seen["commit"])
        self.assertEqual(result["result"]["analysis"]["findings"], ["実験後の考察"])
        self.assertEqual(result["result"]["analysis_tests"], ["数値照合"])
        directory = Path(result["result"]["directory"])
        prompt = (directory / "writeup-prompt.txt").read_text()
        # 研究リポジトリの文章の決まり（用語の説明・仕上げの手順）にも従わせる。
        self.assertIn("文章の書き方の決まり", prompt)
        self.assertIn("文章の書き方の決まり", (directory / "prompt.txt").read_text())
        self.assertIn(str(self.store.root / "execution" / "synthetic-attempt" / "output"), prompt)
        branch = nightly_job_branch.branch_name(self.spec["job_id"])
        self.assertEqual(
            self.git("log", "--format=%s", f"{self.commit}..{branch}").splitlines(),
            [
                "nightly: task-001 rev 1の実験結果の記録（night-001）",
                "nightly: task-001 rev 1の実装（night-001）",
            ],
        )
        self.assertEqual(
            self.git("show", f"{branch}:experiments/logbook/writeup.md"), "合成実験のメモ\n"
        )
        report = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        summary = self.store.records()[0]["summary"]
        self.assertTrue(summary["analysis_performed"])
        self.assertEqual(summary["findings"], ["実験後の考察"])
        self.assertIn("実験後の考察", Path(report["result"]["daily"]["report"]).read_text())

    def test_writeup_failure_keeps_experiment_results_reportable(self):
        with patch.object(
            ExecuteExperiment,
            "execute",
            return_value={"status": "COMPLETED", "attempt_id": "synthetic-attempt"},
        ):
            result = self.run_job("experiment_badwriteup", run_experiments=True)
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        self.assertNotIn("analysis", result["result"])
        self.assertIn("analysis_error", result["result"])
        build_container(self.store).get(codex_runner.ReportNightlyJob).execute(self.spec["job_id"])
        summary = self.store.records()[0]["summary"]
        self.assertFalse(summary["analysis_performed"])
        self.assertIn("まとめに失敗", summary["findings"][0])

    def test_experiment_with_unrelated_commit_is_not_launched(self):
        with patch.object(ExecuteExperiment, "execute") as execute:
            result = self.run_job("experiment_wrongcommit", run_experiments=True)
        execute.assert_not_called()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertIn("NIGHTLY_HEAD", result["detail"])

    def test_keep_awake_is_released_after_job(self):
        awake = Mock()
        with patch.object(codex_process, "keep_awake", return_value=awake):
            result = self.run_job()
        self.assertEqual(result["status"], "REPORT_PENDING", result)
        awake.terminate.assert_called_once()

    def test_uncertain_experiment_never_completes_job(self):
        with patch.object(
            ExecuteExperiment,
            "execute",
            return_value={"status": "COLLECTING", "attempt_id": "synthetic-attempt"},
        ):
            result = self.run_job("experiment", run_experiments=True)
        self.assertEqual(result["status"], "UNKNOWN")
        with self.assertRaises(ResearchError):
            build_container(self.store).get(codex_runner.ReportNightlyJob).execute(
                self.spec["job_id"]
            )

    def test_backup_restoration_quarantines_even_pending(self):
        self.jobs.register(self.spec_file)
        backup = self.root / "backup"
        create_backup(self.store, backup)
        restored = self.root / "restored"
        restore_backup(backup, restored)
        jobs = NightlyJobs(Store(restored))
        self.assertEqual(jobs.get(self.spec["job_id"])["status"], "UNKNOWN")
        with self.assertRaises(ResearchError):
            jobs.claim(self.spec["job_id"])

    def test_cli_register_show_cancel(self):
        args = ["--state-dir", str(self.store.root), "nightly"]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([*args, "register", str(self.spec_file)]), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "PENDING")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([*args, "show", self.spec["job_id"]]), 0)
            self.assertEqual(main([*args, "cancel", self.spec["job_id"]]), 2)

    def test_saved_daily_can_be_published_without_new_revision(self):
        self.run_job()
        local = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        with patch.object(SyncAfterImport, "execute", return_value={"status": "DONE"}) as sync:
            published = (
                build_container(self.store)
                .get(codex_runner.ReportNightlyJob)
                .execute(self.spec["job_id"], publish=True)
            )
        sync.assert_called_once()
        self.assertEqual(published["result"]["daily"]["sync"]["status"], "DONE")
        self.assertEqual(
            local["result"]["daily"]["snapshot_hash"], published["result"]["daily"]["snapshot_hash"]
        )
        self.assertEqual(len(self.store.records()), 1)

    def test_failed_report_is_saved_and_idempotent(self):
        self.run_job("failure")
        first = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"]),
            first,
        )

    def test_backup_preserves_review_logs(self):
        result = self.run_job()
        relative = Path(result["result"]["directory"]).relative_to(self.store.root)
        backup = self.root / "backup"
        create_backup(self.store, backup)
        self.assertTrue((backup / relative / "events.jsonl").exists())
        self.assertTrue((backup / relative / nightly_job_branch.REPORT_COPY).exists())
        restored = self.root / "restored"
        restore_backup(backup, restored)
        job = NightlyJobs(Store(restored)).get(self.spec["job_id"])
        self.assertEqual(job["status"], "UNKNOWN")
        self.assertEqual(job["result"]["directory"], str(restored / relative))
        self.assertIn("synthetic change", (restored / relative / "changes.patch").read_text())

    def test_project_config_is_rejected_before_codex_spawn(self):
        (self.repo / ".codex").mkdir()
        (self.repo / ".codex/config.toml").write_text('model_provider="untrusted"')
        self.git("add", ".codex")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "config",
        )
        self.spec["code_commit"] = self.git("rev-parse", "HEAD").strip()
        self.save_spec()
        result = self.run_job()
        self.assertEqual(result["status"], "HELD")
        self.assertNotIn("pid", result["result"])

    def test_experiment_cancellation_propagates_to_job(self):
        def execute(path, **options):
            self.jobs.cancel(self.spec["job_id"])
            self.assertTrue(options["cancelled"]())
            return {"status": "CANCELLED", "attempt_id": "synthetic-attempt"}

        with patch.object(ExecuteExperiment, "execute", side_effect=execute):
            result = self.run_job("experiment", run_experiments=True)
        self.assertEqual(result["status"], "CANCELLED")

    def test_review_failure_does_not_mark_report_ready(self):
        with patch.object(
            GitNightlyBranch, "save_review", side_effect=ResearchError("synthetic diff failure")
        ):
            result = self.run_job()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertTrue((Path(result["result"]["directory"]) / "review-error.txt").exists())

    def test_output_contract_requires_nonempty_daily_sections(self):
        # 回帰テスト：出力の型が空を許していたとき、実際のCodexが next_actions と limitations を
        # 空で返し、手元のDailyの検査が拒否した。
        final = {
            "findings": ["合成Task完了"],
            "next_actions": ["追加作業なし"],
            "limitations": ["実研究での検証は未実施"],
            "tests": [],
            "experiment_specs": [],
        }
        path = self.root / "final.json"
        schema: Any = codex_process.FINAL_SCHEMA["properties"]
        for field in ("findings", "next_actions", "limitations"):
            with self.subTest(field=field):
                self.assertEqual(schema[field]["minItems"], 1)
                path.write_text(canonical({**final, field: []}))
                with self.assertRaises(ResearchError):
                    codex_process.read_final(path)
        path.write_text(canonical(final))
        self.assertEqual(codex_process.read_final(path), final)

    def test_daily_shows_last_night_work_without_boilerplate(self):
        job = self.run_job()
        report = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        record = self.store.records()[0]
        summary = record["summary"]
        self.assertEqual(summary["planning"]["brief"], job["result"]["brief"])
        self.assertFalse(summary["analysis_performed"])
        text = Path(report["result"]["daily"]["report"]).read_text()
        work, execution = text.split("## 実験の実行状態・結果")
        # どんなTaskだったかをTaskの目的の文で示す。task番号だけにはしない。
        self.assertIn("## 昨夜の作業（", work)
        self.assertIn(self.spec["objective"], work)
        self.assertNotIn("Task task-", work)
        self.assertIn("### やったこと（Codexの報告）\n- 架空データの検証", work)
        self.assertIn("### 未確認のこと・注意点", work)
        self.assertIn("今回は実験を実行していません", execution)
        # 箇条書きはNotionの箇条書きブロックにする。
        blocks = report_blocks(record)
        self.assertIn(["bulleted_list_item", "架空データの検証"], [shape(b) for b in blocks])
        # 未実施のAI考察・定型の確認事項・Codexの次の候補と事前検証は載せない。
        for removed in (
            "AI考察",
            "確認事項",
            "まだ言えないこと",
            "次の候補",
            "事前検証",
            "ローカル台帳",
            summary["planning"]["brief"]["next_actions"][0],
        ):
            self.assertNotIn(removed, text)
        exported = (
            build_container(self.store)
            .get(ExportToNotion)
            .execute(
                "research-daily",
                record["spec"]["experiment_id"],
                "notion:test",
                "11111111-2222-4333-8444-555555555555",
                "66666666-2222-4333-8444-555555555555",
            )
        )
        page = exported["request"]["pages"][0]
        self.assertEqual(page["properties"]["Explanation"], "実験")
        self.assertIn("## 昨夜の作業（", page["content"])
        self.assertNotIn("Daily / ", page["content"])
        self.assertNotIn("元データのハッシュ", page["content"])
        day = record["spec"]["experiment_id"].removeprefix("DAILY-")
        self.assertEqual(page["properties"]["Title"], "Daily " + day.replace("-", "/"))

    def test_refresh_preserves_old_daily_and_does_not_rerun(self):
        self.run_job()
        first = (
            build_container(self.store)
            .get(codex_runner.ReportNightlyJob)
            .execute(self.spec["job_id"])
        )
        first_path = Path(first["result"]["daily"]["report"])
        original = first_path.read_bytes()
        with patch.object(codex_runner.RunNightlyJob, "execute") as execute:
            refreshed = (
                build_container(self.store)
                .get(codex_runner.ReportNightlyJob)
                .execute(self.spec["job_id"], refresh=True)
            )
            again = (
                build_container(self.store)
                .get(codex_runner.ReportNightlyJob)
                .execute(self.spec["job_id"], refresh=True)
            )
        execute.assert_not_called()
        self.assertEqual(first_path.read_bytes(), original)
        self.assertEqual(refreshed["result"]["daily"]["revision"], 2)
        self.assertEqual(again["result"]["daily"]["revision"], 2)
        self.assertEqual(len(self.store.records()), 2)
        for record in self.store.records():
            self.store.verify(record)

    def test_post_results_require_matching_verified_evidence(self):
        with patch.object(
            ExecuteExperiment,
            "execute",
            return_value={"status": "COMPLETED", "attempt_id": "synthetic-attempt"},
        ):
            job = self.run_job("experiment", run_experiments=True)
        link = job["result"]["experiments"][0]
        spec, summary, blobs, _ = load_import(
            Path(__file__).resolve().parents[1] / "examples/historical/import.json"
        )
        spec["project_id"] = self.spec["project_id"]
        evidence, _ = self.store.save_import(
            spec,
            summary,
            blobs,
            digest(canonical(spec).encode()),
            execution={
                "attempt_id": link["attempt_id"],
                "spec_hash": link["spec_hash"],
                "code_commit": self.commit,
            },
        )
        attempts = [
            {
                "attempt_id": link["attempt_id"],
                "spec_hash": link["spec_hash"],
                "status": "COMPLETED",
            }
        ]
        with patch.object(Coordinator, "list", return_value=attempts):
            report = (
                build_container(self.store)
                .get(codex_runner.ReportNightlyJob)
                .execute(self.spec["job_id"])
            )
            text = Path(report["result"]["daily"]["report"]).read_text()
            self.assertIn(f"{spec['experiment_id']}（第1版）：数値検査 適合", text)
            # 本人が読むDailyにはハッシュ値を載せない。出典は実験の記録側に残る。
            self.assertNotIn(evidence["snapshot_hash"], text)
            self.assertIn(" = 2", text)
            self.assertIn(" = 4", text)
            blob = next(iter(evidence["artifact_hashes"]))
            (Path(evidence["artifact_path"]) / blob).write_text("tampered")
            with self.assertRaises(ResearchError):
                build_container(self.store).get(codex_runner.ReportNightlyJob).execute(
                    self.spec["job_id"], refresh=True
                )

    def test_missing_experiment_evidence_is_not_reported_as_success(self):
        with patch.object(
            ExecuteExperiment,
            "execute",
            return_value={"status": "COMPLETED", "attempt_id": "synthetic-attempt"},
        ):
            self.run_job("experiment", run_experiments=True)
        build_container(self.store).get(codex_runner.ReportNightlyJob).execute(self.spec["job_id"])
        record = self.store.records()[0]
        self.assertIn("実行記録が見つかりません", render_report(record))
        self.assertNotIn("数値検査", render_report(record))

    def test_codex_that_does_not_stop_is_reported_as_research_error(self):
        process = Mock(pid=12345)
        process.wait.side_effect = subprocess.TimeoutExpired("codex", 3)
        with (
            patch.object(codex_process.os, "killpg"),
            self.assertRaisesRegex(ResearchError, "止まりません"),
        ):
            codex_process.CodexProcess().stop(process)
