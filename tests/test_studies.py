"""研究固有の定義の登録（project ID・記録種別の重複、Dailyで読む資料）。"""

import unittest

from research_os import research
from research_os.domain.models.kinds import ResultKind
from research_os.research.base import DEFAULT_DAILY_REFERENCES, Study


class RegistryTests(unittest.TestCase):
    def test_registered_studies_are_indexed_by_project_id(self):
        for project_id, study in research.STUDIES.items():
            self.assertEqual(study.project_id, project_id)
            for name in study.kinds:
                self.assertIs(research.KINDS[name], study.kinds[name])

    def test_duplicate_project_or_kind_is_rejected(self):
        kind = ResultKind()
        with self.assertRaisesRegex(ValueError, "project ID"):
            research._registry((Study("a", "A"), Study("a", "B")))
        with self.assertRaisesRegex(ValueError, "記録種別"):
            research._registry((Study("a", "A", {"x": kind}), Study("b", "B", {"x": kind})))
        with self.assertRaisesRegex(ValueError, "記録種別"):
            research._registry((Study("a", "A", {"daily": kind}),))

    def test_daily_references_fall_back_to_defaults(self):
        self.assertEqual(research.daily_references("unregistered"), DEFAULT_DAILY_REFERENCES)
        study = next(iter(research.STUDIES.values()))
        self.assertEqual(research.daily_references(study.project_id), study.daily_references)


if __name__ == "__main__":
    unittest.main()
