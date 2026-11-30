"""実験の作業領域を、固定commitのGitのファイルと照合済みの入力から用意する。"""

import shutil
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment.spec import validate
from research_os.domain.models.validation import canonical, digest, parse_json
from research_os.domain.services.experiment_sources import IExperimentWorkspace
from research_os.domain.services.file_writer import IFileWriter
from research_os.infrastructures.git.experiment_sources import git, verify_sources


def stage(spec, destination, files: IFileWriter):
    """Copy fixed Git files and verified inputs without following archive links."""
    validate(spec)
    verify_sources(spec)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    try:
        code = destination / "code"
        code.mkdir()
        tree = git(spec["repository"], "ls-tree", "-rz", "--full-tree", spec["code_commit"])
        links = []
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            path = Path(raw_path.decode("utf-8"))
            if (
                path.is_absolute()
                or ".." in path.parts
                or kind != b"blob"
                or mode not in {b"100644", b"100755", b"120000"}
            ):
                raise ResearchError("固定コードに未対応のリンク・サブモジュールがあります")
            target = code / path
            content = git(spec["repository"], "cat-file", "blob", oid.decode())
            if mode == b"120000":
                links.append((target, content.decode()))
                continue
            files.write(target, content)
            target.chmod(0o500 if mode == b"100755" else 0o400)
        for target, link in links:
            if Path(link).is_absolute():
                raise ResearchError("固定コードに絶対パスのリンクがあります")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(link)
        for target, _ in links:
            if not target.resolve().is_relative_to(code):
                raise ResearchError("固定コードに範囲外のリンクがあります")
        if (
            digest((code / spec["environment_lock_path"]).read_bytes())
            != spec["environment_lock_sha256"]
        ):
            raise ResearchError("展開した依存ロックが固定仕様と一致しません")
        raw = Path(spec["inputs"]["manifest"]).read_bytes()
        if digest(raw) != spec["inputs"]["manifest_sha256"]:
            raise ResearchError("準備中に入力manifestが変わりました")
        manifest = parse_json(raw)
        copied = []
        for index, item in enumerate(manifest["files"]):
            data = Path(item["path"]).read_bytes()
            if digest(data) != item["sha256"]:
                raise ResearchError("準備中に入力ファイルが変わりました")
            relative = f"inputs/{index:06d}"
            files.write(destination / relative, data)
            (destination / relative).chmod(0o400)
            copied.append(
                {"original_path": item["path"], "staged_path": relative, "sha256": item["sha256"]}
            )
        files.write(destination / "inputs.json", canonical({"files": copied}).encode())
        files.write(destination / "spec.json", canonical(spec).encode())
        (destination / "output").mkdir()
        return {
            "directory": str(destination),
            "input_files": len(copied),
            "spec_hash": digest(canonical(spec).encode()),
            "executable": False,
        }
    except BaseException:
        shutil.rmtree(destination)
        raise


class GitExperimentWorkspace(IExperimentWorkspace):
    def __init__(self, files: IFileWriter):
        self.files = files

    def stage(self, spec, destination):
        return stage(spec, destination, self.files)
