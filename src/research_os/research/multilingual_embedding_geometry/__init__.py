"""研究固有の処理：Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings。"""

from pathlib import Path

from research_os.research.base import Study, StudyCommand
from research_os.research.multilingual_embedding_geometry.dcld_unit_comparison import (
    load_dcld_unit_comparison,
)
from research_os.research.multilingual_embedding_geometry.discovery import discover
from research_os.research.multilingual_embedding_geometry.report import KIND, UnitComparison


def _repository(parser):
    parser.add_argument("repository", type=Path)


def _import_arguments(parser):
    _repository(parser)
    parser.add_argument("--revision", type=int, default=1)


STUDY = Study(
    project_id="multilingual-embedding-geometry",
    title="Domain-Conditioned Language Geometry in Frozen Multilingual LLM Embeddings",
    kinds={KIND: UnitComparison()},
    commands=(
        StudyCommand(
            "discover",
            "研究コードを実行せず、実験メモとmanifestに記録された結果を探す",
            _repository,
            lambda args, ports: discover(args.repository),
        ),
        StudyCommand(
            "import-dcld-unit-comparison",
            "2026-09-20の保存済みDCLD尺度比較4条件を取り込む",
            _import_arguments,
            lambda args, ports: load_dcld_unit_comparison(
                args.repository, args.revision, git=ports.git
            ),
            imports_result=True,
        ),
    ),
    daily_references=(
        "implementation_status.md",
        "resarch_plan.md",
        "research/tasks/README.md",
        "research/tasks/*.json",
        "experiments/logbook/",
    ),
)
