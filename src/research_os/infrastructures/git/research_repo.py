"""研究リポジトリへの本人名義の操作：手元mainの早送り、Taskのpush、夜間用ブランチのPR。

push・PR作成は本人の環境（SSH鍵・署名設定・ghの認証）で行うため `vcs.user_git` を使う。
Codexが編集した作業領域の検査には、利用者設定を読まない `vcs.git` を使う。
"""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from research_os.domain.models import task_refs
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.nightly_job.status import STATUS_LABELS
from research_os.domain.models.text import shorten
from research_os.domain.models.validation import identifier
from research_os.domain.services.research_repository import IResearchRepository
from research_os.infrastructures.git import nightly_branch
from research_os.infrastructures.git.vcs import user_git

# ---- 手元のmainをorigin/mainへ早送りする --------------------------------------------


def _checked_out(repository, branch):
    """branchをcheckoutしている作業ツリー（linked worktreeを含む）のパスを返す。なければNone。"""
    listing = user_git(repository, "worktree", "list", "--porcelain")
    path = None
    for line in listing.splitlines():
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def sync_local_main(repository, *, branch="main"):
    """origin/<branch>を取得し、手元の<branch>を早送りできるときだけ進める。

    本人の作業を失わないよう、次の場合は何もしない（state=skipped）。
    - 手元の<branch>にorigin/<branch>へ含まれないcommitがある
    - <branch>をcheckoutしている作業ツリーに、trackedファイルの未commitの変更がある
    - 早送りでuntrackedファイルが上書きされる（git merge --ff-onlyが拒否する）
    <branch>がどこにもcheckoutされていなければ、作業ツリーに触れずにrefだけ進める。
    """
    remote_ref, local_ref = f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"
    user_git(repository, "fetch", "--quiet", "origin", error="git fetch originに失敗しました")
    remote = user_git(repository, "rev-parse", "--verify", remote_ref + "^{commit}")
    try:
        local = user_git(repository, "rev-parse", "--verify", "--quiet", local_ref + "^{commit}")
    except ResearchError:
        return {
            "state": "skipped",
            "detail": f"手元に{branch}ブランチがありません",
            "remote": remote,
        }
    # 壁打ちのCodexが読む作業ツリーのブランチ（detached HEADなら"HEAD"）。
    head = user_git(repository, "rev-parse", "--abbrev-ref", "HEAD")
    state = {"local": local, "remote": remote, "repository_head": head}
    if local == remote:
        return {"state": "current", **state}
    try:
        user_git(repository, "merge-base", "--is-ancestor", local, remote)
    except ResearchError:
        return {
            "state": "skipped",
            "detail": f"手元の{branch}にorigin/{branch}にないcommitがあります",
            **state,
        }
    worktree = _checked_out(repository, branch)
    if worktree is None:
        # checkoutされていないので、作業ツリーを変えずにrefだけ進める（旧値が変わっていれば失敗）。
        user_git(
            repository, "update-ref", "-m", "research-os: fast-forward", local_ref, remote, local
        )
        return {"state": "updated", **state, "local": remote}
    if user_git(worktree, "status", "--porcelain", "--untracked-files=no"):
        return {
            "state": "skipped",
            "detail": f"{branch}の作業ツリーに未commitの変更があります",
            **state,
        }
    try:
        user_git(worktree, "merge", "--ff-only", "--quiet", remote_ref)
    except ResearchError:
        return {
            "state": "skipped",
            "detail": f"{branch}を早送りできませんでした（untrackedファイルと衝突する可能性があります）",
            **state,
        }
    return {"state": "updated", **state, "local": remote}


# ---- 研究リポジトリへのTaskのcommit・push ------------------------------------------


def next_task_id(repository, base):
    listing = user_git(repository, "ls-tree", "--name-only", base, "research/tasks/")
    numbers = [
        int(m.group(1))
        for name in listing.splitlines()
        if (m := re.fullmatch(r"research/tasks/task-(\d{3,})\.json", name))
    ]
    return f"task-{max(numbers, default=0) + 1:03d}"


def push_task(repository, project_id, task_id, revision, body, *, branch="main"):
    """作業ツリー・HEADに触れずにorigin/mainの先頭へTaskを1件commitしてpushする。"""
    user_git(repository, "fetch", "--quiet", "origin", error="git fetch originに失敗しました")
    base = user_git(repository, "rev-parse", "--verify", f"refs/remotes/origin/{branch}^{{commit}}")
    task_id = task_id or next_task_id(repository, base)
    identifier(task_id, "task_id")
    content = {
        "schema_version": 1,
        "project_id": project_id,
        "task_id": task_id,
        "task_revision": revision,
        **{k: body[k] for k in task_refs.TASK_FIELDS},
    }
    data = (json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode()
    blob = user_git(repository, "hash-object", "-w", "--stdin", data=data)
    path = task_refs.task_path(task_id)
    with tempfile.TemporaryDirectory() as temporary:
        index = {"GIT_INDEX_FILE": str(Path(temporary) / "index")}
        user_git(repository, "read-tree", base, env=index)
        user_git(
            repository, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=index
        )
        tree = user_git(repository, "write-tree", env=index)
    verb = "追加" if revision == 1 else f"rev {revision}に訂正"
    commit = user_git(
        repository,
        "commit-tree",
        tree,
        "-p",
        base,
        "-m",
        f"task: {task_id}を{verb}（Slack Daily）",
    )
    user_git(
        repository,
        "push",
        "--quiet",
        "origin",
        f"{commit}:refs/heads/{branch}",
        error="研究リポジトリへのpushに失敗しました（mainが先に進んだ可能性があります）",
    )
    user_git(repository, "fetch", "--quiet", "origin", error="push後のfetchに失敗しました")
    return task_id, commit


# ---- 夜間用ブランチをpushしてPRを作る ---------------------------------------------


def pr_body(job, html_path):
    spec, result = job["spec"], job["result"]
    brief = result.get("brief") or {}
    analysis = result.get("analysis") or {}
    lines = [
        f"Research OSの夜間ジョブ `{job['job_id']}` でCodexが実装した変更です。"
        "内容を確認してからマージしてください。",
        "",
        f"- Task：`{spec['task_id']}` rev {spec['task_revision']}"
        f"（`research/tasks/{spec['task_id']}.json`）",
        f"- 状態：{STATUS_LABELS.get(job['status'], job['status'])}",
        f"- 起点commit：{spec['code_commit']}",
    ]
    if html_path:
        lines.append(f"- 実装レポート：`{html_path}`")
    lines += ["", "## 目的", "", shorten(spec.get("objective", ""), 2000)]
    sections = (
        ("やったこと", brief.get("findings")),
        ("検証", result.get("tests")),
        ("未完了・注意点", brief.get("limitations")),
        ("次の候補", brief.get("next_actions")),
        ("実験結果から分かったこと", analysis.get("findings")),
        ("実験結果の限界", analysis.get("limitations")),
    )
    for title, items in sections:
        if items:
            lines += ["", f"## {title}", ""]
            lines += [f"- {shorten(item, 1500)}" for item in items[:10]]
    return "\n".join(lines) + "\n"


def open_pull_request(repository, job, *, base="main", gh="gh"):
    """夜間ジョブが研究リポジトリにcommitした夜間用ブランチをpushしてPRを作る。

    変更がなければNoneを返す。push・PR作成は本人の環境（認証情報）で行う。
    """
    spec = job["spec"]
    branch = job["result"].get("branch")
    if not branch:
        return None
    if branch != nightly_branch.branch_name(job["job_id"]):
        raise ResearchError("夜間用ブランチの名前がジョブと一致しません")
    try:
        head = user_git(repository, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")
    except ResearchError:
        # 変更がなかった夜はランナーがブランチを消している。
        return None
    if head == spec["code_commit"]:
        return None
    html = nightly_branch.saved_report(job["result"].get("directory"))
    # Codexが履歴を書き換えていないこと（登録したTaskのcommitから続いていること）を確かめる。
    user_git(
        repository,
        "merge-base",
        "--is-ancestor",
        spec["code_commit"],
        head,
        error="夜間の変更が登録したTaskのcommitから続いていません",
    )
    user_git(
        repository,
        "push",
        "--quiet",
        "origin",
        f"{head}:refs/heads/{branch}",
        error=f"{branch}へのpushに失敗しました",
    )
    relative = nightly_branch.report_path(job["job_id"]) if html else None
    url = _gh(repository, gh, "pr", "view", branch, "--json", "url", "--jq", ".url", check=False)
    if not url:
        url = _gh(
            repository,
            gh,
            "pr",
            "create",
            "--base",
            base,
            "--head",
            branch,
            "--title",
            shorten(
                f"[Research OS] {spec['task_id']} rev {spec['task_revision']}: "
                + spec.get("objective", ""),
                120,
            ),
            "--body-file",
            "-",
            data=pr_body(job, relative).encode(),
        ).splitlines()[-1]
    if not re.fullmatch(r"https://\S+/pull/\d+", url):
        raise ResearchError("PRのURLを確認できません")
    return {"branch": branch, "commit": head, "url": url, "html": str(html) if html else None}


def pull_request_state(repository, url, *, gh="gh"):
    """PRの状態（OPEN・MERGED・CLOSED）を返す。確認できなければNone。"""
    state = _gh(repository, gh, "pr", "view", url, "--json", "state", "--jq", ".state", check=False)
    return state if state in {"OPEN", "MERGED", "CLOSED"} else None


def merge_pull_request(repository, url, *, gh="gh"):
    """本人の「マージ」の返信でだけ呼ぶ。ブランチ保護・競合で失敗したらそのまま伝える。"""
    _gh(
        repository,
        gh,
        "pr",
        "merge",
        url,
        "--merge",
        error="PRをマージできませんでした（競合・ブランチ保護・必須チェックをGitHubで確認してください）",
    )


def _gh(repository, executable, *args, data=None, check=True, error=None):
    """GitHub CLIを本人の環境で実行する。check=Falseなら失敗時に空文字を返す。"""
    try:
        result = subprocess.run(
            [str(executable), *args],
            cwd=repository,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
            input=data,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if not check:
            return ""
        raise ResearchError("GitHub CLI（gh）を実行できませんでした") from exc
    if result.returncode:
        if not check:
            return ""
        raise ResearchError(error or "PRの作成に失敗しました（ghの認証・権限を確認してください）")
    return result.stdout.decode().strip()


class GitResearchRepository(IResearchRepository):
    def sync_local_main(self, repository):
        return sync_local_main(repository)

    def push_task(self, repository, project_id, task_id, revision, body):
        return push_task(repository, project_id, task_id, revision, body)

    def open_pull_request(self, repository, job):
        return open_pull_request(repository, job)

    def pull_request_state(self, repository, url):
        return pull_request_state(repository, url)

    def merge_pull_request(self, repository, url):
        merge_pull_request(repository, url)
