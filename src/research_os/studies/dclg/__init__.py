"""多言語埋め込み研究（DCLG）の保存済み結果の探索・取り込み。"""

from pathlib import Path

from ..base import StudyCommand
from .discovery import discover_dclg
from .importer import load_dclg_comparison
from .report import KIND, UnitComparison


def _repository(parser):
    parser.add_argument("repository", type=Path)


def _import_arguments(parser):
    _repository(parser)
    parser.add_argument("--revision", type=int, default=1)


KINDS = {KIND: UnitComparison()}
COMMANDS = (
    StudyCommand(
        "discover-dclg",
        "研究コードを実行せずDCLGの既存結果を探す",
        _repository,
        lambda args: discover_dclg(args.repository),
    ),
    StudyCommand(
        "import-dclg-unit-comparison",
        "2026-09-20の保存済みDCLG比較4条件を取り込む",
        _import_arguments,
        lambda args: load_dclg_comparison(args.repository, args.revision),
        imports_result=True,
    ),
)
