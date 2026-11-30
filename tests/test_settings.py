"""設定ファイルのparse（strict・不変・未知項目の拒否・エラーに入力値を出さない）。"""

import json
import tempfile
import unittest
from datetime import time
from pathlib import Path

from pydantic import ValidationError

from research_os.domain.models import settings
from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.config.config_files import load_settings

STUDY = {
    "channel_id": "C0TEST",
    "project_id": "study-a",
    "morning_time": "08:00",
    "night_start": "01:00",
    "night_deadline": "06:00",
}
DAILY = {"team_id": "T0TEST", "user_id": "U0OWNER", "studies": [STUDY]}
BRIDGE = {
    "base_url": "https://intake.example.invalid/",
    "mac_id": "mac",
    "projects": {"study-a": {"repository": "/r", "code_commit": "0" * 40}},
}


class ParseTests(unittest.TestCase):
    def parse(self, model, value):
        return settings.parse(model, value, "テスト設定")

    def test_daily_times_become_clock_times_and_are_shared_per_study(self):
        config = self.parse(settings.SlackDailyConfig, DAILY)
        self.assertEqual(config.studies[0].night_start, time(1, 0))
        daily = config.dailies()[0]
        self.assertEqual((daily.user_id, daily.channel_id), ("U0OWNER", "C0TEST"))

    def test_legacy_single_study_form_is_read(self):
        legacy = {"team_id": "T0TEST", "user_id": "U0OWNER", **STUDY}
        self.assertEqual(
            self.parse(settings.SlackDailyConfig, legacy),
            self.parse(settings.SlackDailyConfig, DAILY),
        )

    def test_unknown_fields_and_implicit_conversion_are_rejected(self):
        for value in (
            {**DAILY, "extra": 1},
            {**DAILY, "studies": [{**STUDY, "project_id": 1}]},
            {**DAILY, "studies": [{**STUDY, "morning_time": "8:00"}]},
            {**DAILY, "studies": []},
            {**DAILY, "studies": [STUDY, {**STUDY, "project_id": "study-b"}]},
            {**DAILY, "chat_codex": {"model": "gpt-6-sol"}},
        ):
            with self.assertRaises(ResearchError):
                self.parse(settings.SlackDailyConfig, value)

    def test_bridge_origin_is_normalized_and_commit_is_checked(self):
        config = self.parse(settings.BridgeConfig, BRIDGE)
        self.assertEqual(config.base_url, "https://intake.example.invalid")
        for value in (
            {**BRIDGE, "base_url": "http://intake.example.invalid"},
            {**BRIDGE, "base_url": "https://user:pw@intake.example.invalid"},
            {**BRIDGE, "projects": {}},
            {**BRIDGE, "projects": {"study-a": {"repository": "/r", "code_commit": "main"}}},
        ):
            with self.assertRaises(ResearchError):
                self.parse(settings.BridgeConfig, value)

    def test_errors_name_the_field_without_echoing_the_value(self):
        secret = "https://token-in-url:s3cret@intake.example.invalid"
        with self.assertRaises(ResearchError) as caught:
            self.parse(settings.BridgeConfig, {**BRIDGE, "base_url": secret})
        message = str(caught.exception)
        self.assertIn("テスト設定のbase_url", message)
        self.assertNotIn("s3cret", message)
        # Pydanticの例外自体も入力値を含めない（hide_input_in_errors）。
        with self.assertRaises(ValidationError) as raw:
            settings.BridgeConfig.model_validate({**BRIDGE, "base_url": secret})
        self.assertNotIn("s3cret", str(raw.exception))

    def test_settings_are_immutable_and_with_commit_copies(self):
        config = self.parse(settings.BridgeConfig, BRIDGE)
        with self.assertRaises(ValidationError):
            config.mac_id = "other"
        changed = config.with_commit("study-a", "1" * 40)
        self.assertEqual(changed.projects["study-a"].code_commit, "1" * 40)
        self.assertEqual(config.projects["study-a"].code_commit, "0" * 40)

    def test_load_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bridge.json"
            path.write_text(json.dumps(BRIDGE)[:-1] + ', "mac_id": "other"}')
            with self.assertRaisesRegex(ResearchError, "重複"):
                load_settings(settings.BridgeConfig, path, "接続設定")


if __name__ == "__main__":
    unittest.main()
