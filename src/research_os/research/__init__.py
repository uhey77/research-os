from research_os.research import multilingual_embedding_geometry
from research_os.research.base import DEFAULT_DAILY_REFERENCES, Study

# 研究はproject ID（受付API・Macの接続設定・Taskと共通）で識別する。
# 新しい研究は `research/<研究>/` に `STUDY = base.Study(...)` を定義してここに加える。
# 共通モジュールは研究名で分岐せず、このモジュールの関数だけを使う。
_STUDIES: tuple[Study, ...] = (multilingual_embedding_geometry.STUDY,)


def _registry(studies):
    by_project, kinds = {}, {}
    for study in studies:
        if study.project_id in by_project:
            raise ValueError(f"project IDが重複しています: {study.project_id}")
        by_project[study.project_id] = study
        for name, kind in study.kinds.items():
            if name == "daily" or name in kinds:
                raise ValueError(f"記録種別が重複しています: {name}")
            kinds[name] = kind
    return by_project, kinds


STUDIES, KINDS = _registry(_STUDIES)


def daily_references(project_id):
    """Dailyの壁打ちで示す資料。研究固有の定義がないprojectは既定の資料を使う。"""
    study = STUDIES.get(project_id)
    return study.daily_references if study else DEFAULT_DAILY_REFERENCES
