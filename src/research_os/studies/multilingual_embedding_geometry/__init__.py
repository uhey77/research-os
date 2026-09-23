"""研究固有の処理：Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings。"""

from pathlib import Path

from ..base import StudyCommand
from .dcld_unit_comparison import load_dcld_unit_comparison
from .discovery import discover
from .report import KIND, UnitComparison

# Cloudflareの受付API（ALLOWED_PROJECTS）・Macの接続設定（projects）と同じproject ID。
PROJECT_ID = "multilingual-embedding-geometry"
TITLE = "Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings"


def _repository(parser):
    parser.add_argument("repository", type=Path)


def _import_arguments(parser):
    _repository(parser)
    parser.add_argument("--revision", type=int, default=1)


KINDS = {KIND: UnitComparison()}
COMMANDS = (
    StudyCommand(
        "discover",
        "研究コードを実行せず、実験メモとmanifestに記録された結果を探す",
        _repository,
        lambda args: discover(args.repository),
    ),
    StudyCommand(
        "import-dcld-unit-comparison",
        "2026-09-20の保存済みDCLD尺度比較4条件を取り込む",
        _import_arguments,
        lambda args: load_dcld_unit_comparison(args.repository, args.revision),
        imports_result=True,
    ),
)
