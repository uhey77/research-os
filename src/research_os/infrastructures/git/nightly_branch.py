"""研究リポジトリの夜間用ブランチの準備・commit・後始末と、夜間レポートの置き場所。"""

import os
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.branch import (
    REPORT_COPY,
    branch_name,
    commit_message,
    report_path,
)
from research_os.domain.models.nightly_job.spec import remaining_timeout, timestamp
from research_os.domain.models.validation import canonical
from research_os.domain.services.nightly_branch import INightlyBranch
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.git import vcs

MAX_REPORT_BYTES = 20 * 1024 * 1024


def report_html(workspace, job_id):
    """研究リポジトリ内の実装レポートHTMLを返す。無い・範囲外・大きすぎる場合はNone。"""
    path = Path(workspace) / report_path(job_id)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_REPORT_BYTES:
        return None
    if not path.resolve().is_relative_to(Path(workspace).resolve()):
        return None
    return path


def saved_report(directory):
    """ジョブの記録ディレクトリに写した実装レポートHTMLを返す。無ければNone。"""
    if not directory:
        return None
    path = Path(directory) / REPORT_COPY
    return path if path.is_file() and not path.is_symlink() else None


def git(repository, *args, timeout=30, error="研究リポジトリのGit操作に失敗しました"):
    return vcs.git(repository, *args, timeout=timeout, error=error)


def untracked(repository, timeout=30):
    """.gitignoreに当たらないuntrackedファイルの集合。入れ子のリポジトリは末尾が/になる。"""
    listing = git(repository, "ls-files", "--others", "--exclude-standard", "-z", timeout=timeout)
    return set(listing.split(b"\0")) - {b""}


def prepare_branch(spec, directory):
    """研究リポジトリそのものに夜間用ブランチを作ってcheckoutする。

    Git管理外の既存データ・.venv等をそのまま使うため、cloneは作らない。本人の作業を
    壊さないよう、trackedファイルに未commitの変更があれば起動しない。元からある
    untrackedファイルは記録し、夜間の変更のcommitに含めない。
    """
    deadline = timestamp(spec["deadline"])

    def bounded_git(*args, error="研究リポジトリのGit操作に失敗しました"):
        return git(repository, *args, timeout=remaining_timeout(deadline), error=error)

    repository = Path(spec["repository"]).resolve(strict=True)
    if Path(bounded_git("rev-parse", "--show-toplevel").decode().strip()).resolve() != repository:
        raise ResearchError("repositoryにはGitルートを指定してください")
    # Slack Dailyはorigin/mainへpushするため、remote-tracking refにしか無いcommitも受け付ける。
    commit = (
        bounded_git(
            "rev-parse",
            "--verify",
            spec["code_commit"] + "^{commit}",
            error="固定commitを確認できません",
        )
        .decode()
        .strip()
    )
    if commit != spec["code_commit"]:
        raise ResearchError("固定commitを確認できません")
    if bounded_git("status", "--porcelain", "--untracked-files=no").strip():
        raise ResearchError(
            "研究リポジトリに未commitの変更があるため夜間作業を始めませんでした。"
            "commitまたは退避してから次のTaskを登録してください"
        )
    if (repository / ".codex").exists() or bounded_git(
        "ls-tree", "--name-only", commit, "--", ".codex", ".gitmodules"
    ).strip():
        raise ResearchError("研究リポジトリの.codex設定・submoduleは未対応です")
    for entry in bounded_git("ls-tree", "-r", "-z", commit).split(b"\0"):
        metadata, _, raw_path = entry.partition(b"\t")
        if not metadata.startswith(b"120000 "):
            continue
        link = bounded_git("cat-file", "blob", metadata.split()[2].decode()).decode()
        target = os.path.normpath(repository / os.fsdecode(raw_path) / ".." / link)
        if not Path(target).is_relative_to(repository):
            raise ResearchError("研究リポジトリに範囲外を指すsymlinkがあります")
    branch = branch_name(spec["job_id"])
    if bounded_git("branch", "--list", branch).strip():
        raise ResearchError(f"夜間用ブランチ{branch}が既にあります")
    try:
        original = bounded_git("symbolic-ref", "--quiet", "HEAD").decode().strip()
    except ResearchError:
        original = bounded_git("rev-parse", "HEAD").decode().strip()
    before = untracked(repository, remaining_timeout(deadline))
    state = {
        "repository": str(repository),
        "branch": branch,
        "original": original,
        "commit": commit,
    }
    atomic_write(directory / "branch.json", canonical(state).encode())
    # checkoutに失敗した場合、git checkout -bはブランチを作らない。
    bounded_git(
        "checkout",
        "--quiet",
        "-b",
        branch,
        commit,
        error=f"{branch}へ切り替えられませんでした（untrackedファイルと衝突する可能性があります）",
    )
    return repository, state, before


def stage_new_files(repository, directory, before, *, intent_only=False):
    """夜間に増えたuntrackedファイルだけをindexへ加える。元からあるものと入れ子のリポジトリは除く。"""
    new = sorted(path for path in untracked(repository) - before if not path.endswith(b"/"))
    if not new:
        return
    listing = directory / "new-files.txt"
    atomic_write(listing, b"\0".join(new) + b"\0")
    git(
        repository,
        "--literal-pathspecs",
        "add",
        *(["--intent-to-add"] if intent_only else []),
        "--pathspec-from-file=" + str(listing),
        "--pathspec-file-nul",
        timeout=60,
    )


def commit_changes(repository, directory, before, message):
    """夜間の変更を、checkout中の夜間用ブランチへ本人名義でcommitする。変更がなければ何もしない。

    元からあるuntrackedファイルは含めない。commit後のHEADを返す。
    """
    git(repository, "add", "--update", timeout=60)
    stage_new_files(repository, directory, before)
    if git(repository, "status", "--porcelain", "--untracked-files=no").strip():
        name = vcs.user_config(repository, "user.name") or "Research OS"
        email = vcs.user_config(repository, "user.email") or "research-os@localhost"
        git(
            repository,
            "-c",
            f"user.name={name}",
            "-c",
            f"user.email={email}",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--no-verify",
            "-m",
            message,
            timeout=60,
            error="夜間の変更をcommitできませんでした",
        )
    return git(repository, "rev-parse", "HEAD").decode().strip()


def finish_branch(repository, directory, spec, state, before, stage="実装"):
    """夜間の変更を夜間用ブランチへcommitし、研究リポジトリを元のブランチへ戻す。

    実装レポートHTMLは、朝の報告で添付できるよう記録ディレクトリへ写す。
    変更がなければ空のブランチを消す。commitしたブランチのheadを返す。
    """
    html = report_html(repository, spec["job_id"])
    if html is not None:
        atomic_write(directory / REPORT_COPY, html.read_bytes())
    head = commit_changes(repository, directory, before, commit_message(spec, stage))
    original = state["original"]
    if original.startswith("refs/heads/"):
        git(repository, "checkout", "--quiet", original.removeprefix("refs/heads/"), timeout=60)
    else:
        git(repository, "checkout", "--quiet", "--detach", original, timeout=60)
    if head == state["commit"]:
        git(repository, "branch", "--quiet", "-D", state["branch"])
    return head


def save_review(workspace, directory, commit, before=frozenset()):
    # 元からあるuntrackedファイルは本人のもの。夜間に増えたファイルだけを差分へ含める。
    stage_new_files(workspace, directory, before, intent_only=True)
    atomic_write(
        directory / "changes.patch", git(workspace, "diff", "--binary", commit, timeout=10)
    )
    atomic_write(directory / "worktree-status.txt", git(workspace, "status", "--short", timeout=10))


class GitNightlyBranch(INightlyBranch):
    def prepare(self, spec, directory):
        return prepare_branch(spec, directory)

    def head_commit(self, workspace):
        return git(workspace, "rev-parse", "HEAD").decode().strip()

    def commit(self, workspace, directory, before, message):
        return commit_changes(workspace, directory, before, message)

    def save_review(self, workspace, directory, commit, before=frozenset()):
        save_review(workspace, directory, commit, before)

    def finish(self, workspace, directory, spec, branch, before, stage="実装"):
        finish_branch(workspace, directory, spec, branch, before, stage)

    def saved_report(self, directory):
        return saved_report(directory)
