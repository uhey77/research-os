"""設定ファイルを読み、domain の設定の型に変換する。"""

from pathlib import Path

from research_os.domain.models.settings import Settings, SlackDailyConfig, parse
from research_os.domain.models.validation import parse_json


def load_settings[T: Settings](model: type[T], path, label) -> T:
    return parse(model, parse_json(Path(path).read_bytes()), label)


def load_slack_daily_config(path) -> SlackDailyConfig:
    """Slack Dailyの設定を読む。1研究だけの旧形式もそのまま読める。"""
    return load_settings(SlackDailyConfig, path, "Slack Daily設定")
