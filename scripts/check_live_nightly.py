"""Opt-in, one-shot real Codex smoke test; no experiments or external publishing."""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from research_os.controllers.container import build_container
from research_os.domain.models.validation import canonical, digest
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.git import nightly_branch
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.nightly import codex_runner
from research_os.usecase.nightly.register_nightly_job import RegisterNightlyJob

BASE = "# Synthetic nightly check\n\nThis repository contains synthetic data only.\n"
ADDITION = "\n## 動作確認\n\n夜間ランナーの合成TaskでREADMEを更新しました。\n"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscription-only-confirmed", action="store_true", required=True)
    parser.add_argument("--root", type=Path, required=True, help="未作成の検証専用ディレクトリ")
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    source = root / "source"
    source.mkdir()
    git = nightly_branch.git
    git(source, "init", "-q")
    (source / "README.md").write_text(BASE)
    (source / "verify_readme.py").write_text(
        "from pathlib import Path\n"
        f"expected = {BASE + ADDITION!r}\n"
        "assert Path('README.md').read_text() == expected\n"
        "print('README_CHECK_PASSED')\n"
    )
    git(source, "add", ".")
    git(
        source,
        "-c",
        "user.name=Research OS synthetic check",
        "-c",
        "user.email=synthetic@example.invalid",
        "commit",
        "-qm",
        "Synthetic nightly fixture",
    )
    commit = git(source, "rev-parse", "HEAD").decode().strip()
    # Deliberately dirty original files: the private clone must leave these untouched.
    (source / "README.md").write_text(BASE + "\nUncommitted user work: preserve this.\n")
    (source / "user-notes.txt").write_text("Untracked synthetic user notes: preserve this.\n")
    before = {p.name: digest(p.read_bytes()) for p in source.iterdir() if p.is_file()}
    original_status = git(source, "status", "--porcelain").decode()
    store = Store(root / "state")
    start = datetime.now(ZoneInfo("Asia/Tokyo"))
    spec = {
        "schema_version": 1,
        "job_id": "live-codex-smoke",
        "project_id": "synthetic-nightly",
        "scheduled_date": start.date().isoformat(),
        "kind": "nightly",
        "task_id": "synthetic-readme-edit",
        "task_revision": 1,
        "objective": "README.mdの末尾に次の文字列だけを追加してください: "
        + json.dumps(ADDITION, ensure_ascii=False),
        "rationale": "本人が依頼した実Codexランナーの動作確認。すべて合成データ。",
        "acceptance_criteria": "README.md以外は変更しない。python3 verify_readme.pyを実行しREADME_CHECK_PASSEDを確認する。commit・実験・外部投稿をしない。最終JSONのexperiment_specsは空配列。",
        "not_before": (start - timedelta(seconds=1)).isoformat(),
        "deadline": (start + timedelta(minutes=5)).isoformat(),
        "weekly": False,
        "repository": str(source),
        "code_commit": commit,
    }
    path = root / "job.json"
    atomic_write(path, canonical(spec).encode())
    atomic_write(
        root / "source-before.json",
        canonical({"files": before, "commit": commit, "status": original_status}).encode(),
    )
    build_container(store).get(RegisterNightlyJob).execute(path)
    print(
        canonical(
            {"check_directory": str(root), "status": "STARTING", "deadline": spec["deadline"]}
        ),
        flush=True,
    )
    job = (
        build_container(store)
        .get(codex_runner.RunNightlyJob)
        .execute(spec["job_id"], subscription_only_confirmed=True)
    )
    atomic_write(root / "run-result.json", canonical(job).encode())
    print(
        canonical(
            {
                "status": job["status"],
                "detail": job["detail"],
                "directory": job["result"].get("directory"),
            }
        ),
        flush=True,
    )
    after = {p.name: digest(p.read_bytes()) for p in source.iterdir() if p.is_file()}
    check(before == after, "元のファイルが変わりました")
    check(git(source, "rev-parse", "HEAD").decode().strip() == commit, "元のHEADが変わりました")
    check(
        git(source, "status", "--porcelain").decode() == original_status,
        "元のGit状態が変わりました",
    )
    check(job["status"] == "REPORT_PENDING", "Codex実行が完了していません。記録を照合してください")
    directory = Path(job["result"]["directory"])
    workspace = directory / "workspace"
    check(
        (workspace / "README.md").read_text() == BASE + ADDITION, "期待したREADME編集ではありません"
    )
    check(
        (workspace / "verify_readme.py").read_bytes() == (source / "verify_readme.py").read_bytes(),
        "検証用コードが変更されました",
    )
    check(not (workspace / "user-notes.txt").exists(), "元のuntrackedファイルが混入しました")
    check(
        git(workspace, "diff", "--name-only", commit).decode().splitlines() == ["README.md"],
        "README以外の差分があります",
    )
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
    test_events = [
        e
        for e in events
        if e.get("type") == "item.completed"
        and e.get("item", {}).get("type") == "command_execution"
        and e["item"].get("exit_code") == 0
        and "README_CHECK_PASSED" in e["item"].get("aggregated_output", "")
    ]
    check(bool(test_events), "検証コマンド成功のJSONLイベントがありません")
    for name in ("final.json", "changes.patch", "review.json", "worktree-status.txt"):
        check((directory / name).is_file(), f"成果物不足: {name}")
    report = build_container(store).get(codex_runner.ReportNightlyJob).execute(spec["job_id"])
    check(report["status"] == "COMPLETED", "Daily作成が完了していません")
    check(
        build_container(store).get(codex_runner.ReportNightlyJob).execute(spec["job_id"]) == report,
        "Dailyの再作成が冪等ではありません",
    )
    records = store.records()
    check(
        len(records) == 1 and records[0]["record_type"] == "DAILY",
        "Daily以外の研究記録が作成されました",
    )
    store.verify(records[0])
    receipt = {
        "synthetic": True,
        "status": "PASSED",
        "job_id": spec["job_id"],
        "job_status": report["status"],
        "exit_code": job["result"]["exit_code"],
        "source_unchanged": before == after,
        "source_commit": commit,
        "codex_test_event_verified": True,
        "daily_idempotent": True,
        "experiments": job["result"]["experiments"],
        "sync": report["result"]["daily"]["sync"],
        "directory": str(directory),
        "daily_report": report["result"]["daily"]["report"],
    }
    atomic_write(root / "receipt.json", canonical(receipt).encode())
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
