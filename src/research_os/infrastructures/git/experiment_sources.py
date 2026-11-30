"""実験仕様が指すcommit・入力ファイルを、Gitとハッシュで照合する。"""

from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.spec import sha
from research_os.domain.models.validation import digest, parse_json, require_text
from research_os.domain.services.experiment_sources import IExperimentSources
from research_os.infrastructures.git import vcs


def git(repository, *args):
    return vcs.git(
        repository, *args, timeout=20, error="指定リポジトリ・commit・依存ロックを確認できません"
    )


def verify_sources(spec):
    repo = Path(spec["repository"]).resolve()
    commit = spec["code_commit"]
    if git(repo, "cat-file", "-t", commit).strip() != b"commit":
        raise ResearchError("code_commitはcommitオブジェクトではありません")
    lock = git(repo, "cat-file", "blob", commit + ":" + spec["environment_lock_path"])
    if digest(lock) != spec["environment_lock_sha256"]:
        raise ResearchError("固定commitの依存ロックが一致しません")
    manifest_path = Path(spec["inputs"]["manifest"])
    raw = manifest_path.read_bytes()
    if digest(raw) != spec["inputs"]["manifest_sha256"]:
        raise ResearchError("入力manifestのハッシュが一致しません")
    manifest = parse_json(raw)
    if set(manifest) != {"files"} or not isinstance(manifest["files"], list):
        raise ResearchError("manifestはfiles配列が必要です（入力なしは空配列）")
    seen = set()
    for item in manifest["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ResearchError("入力ファイルにはpathとsha256が必要です")
        path = Path(require_text(item["path"], "input path"))
        if not path.is_absolute() or str(path.resolve()) in seen:
            raise ResearchError("入力パスは絶対パスかつ重複なしで指定してください")
        seen.add(str(path.resolve()))
        if digest(path.read_bytes()) != sha(item["sha256"], "input sha256"):
            raise ResearchError("入力ファイルのハッシュが一致しません")
    output = Path(spec["output_directory"]).resolve()
    if output == repo or repo in output.parents:
        raise ResearchError("出力先は研究リポジトリの外にしてください")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ResearchError("出力先には未使用のディレクトリを指定してください")
    return {
        "code_commit_verified": True,
        "environment_lock_verified": True,
        "input_files_verified": len(seen),
    }


class GitExperimentSources(IExperimentSources):
    def verify(self, spec):
        return verify_sources(spec)

    def repository_root(self, repository):
        return Path(git(repository, "rev-parse", "--show-toplevel").decode().strip()).resolve()
