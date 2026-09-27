"""研究固有の定義の登録（project ID・記録種別の重複、Dailyで読む資料）。"""

import unittest

from research_os import studies
from research_os.kinds import ResultKind
from research_os.studies.base import DEFAULT_DAILY_REFERENCES, Study


class RegistryTests(unittest.TestCase):
    def test_registered_studies_are_indexed_by_project_id(self):
        for project_id, study in studies.STUDIES.items():
            self.assertEqual(study.project_id, project_id)
            for name in study.kinds:
                self.assertIs(studies.KINDS[name], study.kinds[name])

    def test_duplicate_project_or_kind_is_rejected(self):
        kind = ResultKind()
        with self.assertRaisesRegex(ValueError, "project ID"):
            studies._registry((Study("a", "A"), Study("a", "B")))
        with self.assertRaisesRegex(ValueError, "記録種別"):
            studies._registry((Study("a", "A", {"x": kind}), Study("b", "B", {"x": kind})))
        with self.assertRaisesRegex(ValueError, "記録種別"):
            studies._registry((Study("a", "A", {"daily": kind}),))

    def test_daily_references_fall_back_to_defaults(self):
        self.assertEqual(studies.daily_references("unregistered"), DEFAULT_DAILY_REFERENCES)
        study = next(iter(studies.STUDIES.values()))
        self.assertEqual(studies.daily_references(study.project_id), study.daily_references)


if __name__ == "__main__":
    unittest.main()
