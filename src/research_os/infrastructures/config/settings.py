"""設定ファイル（接続設定・Slack Daily設定）の型。外から読む設定はここでparseする。

JSONはまず `validation.parse_json`（重複キーの拒否など）で読み、Pydanticのstrict modeで
型へ変換する。変換後の値は検証済みとして扱い、使う側で再検証しない。
"""

import re
import urllib.parse
from datetime import time
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import parse_json


class Settings(BaseModel):
    """設定の共通の型。暗黙の型変換をせず、未知の項目を拒否し、エラーに入力値を含めない。"""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


def parse[T: Settings](model: type[T], value, label) -> T:
    """dictを設定の型へ変換する。失敗は項目の位置だけを示すResearchErrorにする。"""
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"]) or "全体"
        # カスタムの検査は日本語の理由を持つ。Pydantic既定の検査は項目名だけを示す。
        reason = error["ctx"]["error"] if error["type"] == "value_error" else None
        raise ResearchError(
            f"{label}の{where}が不正です" + (f"：{reason}" if reason else "")
        ) from None


def load[T: Settings](model: type[T], path, label) -> T:
    return parse(model, parse_json(Path(path).read_bytes()), label)


Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
CommitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
SlackTeamId = Annotated[str, StringConstraints(pattern=r"^T[A-Z0-9]+$")]
SlackChannelId = Annotated[str, StringConstraints(pattern=r"^[CG][A-Z0-9]+$")]
SlackUserId = Annotated[str, StringConstraints(pattern=r"^[UW][A-Z0-9]+$")]


def _clock_time(value):
    if isinstance(value, time):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        raise ValueError("HH:MM形式で指定してください")
    return time.fromisoformat(value)


# 設定ファイルでは "HH:MM" の文字列、読み込んだ後は `datetime.time`。
ClockTime = Annotated[time, BeforeValidator(_clock_time)]

# Codex CLIが受け付ける推論レベル（~/.codex/models_cache.json の supported_reasoning_levels）。
ReasoningEffort = Literal["low", "medium", "high", "xhigh", "max", "ultra"]
REASONING_EFFORTS = get_args(ReasoningEffort)


class CodexSettings(Settings):
    """Codexのモデル・推論レベル。未指定ならCodex CLIの既定値を使う。"""

    model: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{0,63}$")]
    reasoning_effort: ReasoningEffort


class ProjectSource(Settings):
    """Macで夜間実行を許可したprojectの、ローカルの研究リポジトリと許可commit。"""

    repository: Annotated[str, StringConstraints(min_length=1)]
    code_commit: CommitSha


def _origin(value):
    url = urllib.parse.urlsplit(value)
    if (
        url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in {"", "/"}
        or not url.hostname
        or (
            url.scheme != "https"
            and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"})
        )
    ):
        raise ValueError("接続先はHTTPS origin、ローカル検証のみloopback HTTPです")
    return value.rstrip("/")


class BridgeConfig(Settings):
    """Macと受付APIの接続設定（bridge.json）。"""

    base_url: Annotated[str, AfterValidator(_origin)]
    mac_id: Identifier
    projects: Annotated[dict[Identifier, ProjectSource], Field(min_length=1)]
    # 任意：夜間実装に使うCodexのモデル・推論レベル。
    codex: CodexSettings | None = None

    def with_commit(self, project_id, commit):
        """指定projectの許可commitだけを差し替えた設定。"""
        source = self.projects[project_id].model_copy(update={"code_commit": commit})
        return self.model_copy(update={"projects": {**self.projects, project_id: source}})


class StudyChannel(Settings):
    """Slack Dailyで1つの研究に割り当てるチャンネルと時刻。"""

    channel_id: SlackChannelId
    project_id: Identifier
    morning_time: ClockTime
    night_start: ClockTime
    night_deadline: ClockTime


class DailySettings(StudyChannel):
    """1つの研究の `Daily` に渡す設定。共通の項目に、その研究の項目を重ねたもの。"""

    team_id: SlackTeamId
    user_id: SlackUserId
    chat_codex: CodexSettings | None = None


MAX_STUDIES = 16


class SlackDailyConfig(Settings):
    """Slack Dailyの設定（slack-daily.json）。研究ごとにチャンネルを1つ割り当てる。"""

    team_id: SlackTeamId
    user_id: SlackUserId
    studies: Annotated[list[StudyChannel], Field(min_length=1, max_length=MAX_STUDIES)]
    # 任意：壁打ちに使うCodexのモデル・推論レベル。
    chat_codex: CodexSettings | None = None

    @model_validator(mode="before")
    @classmethod
    def single_study(cls, value):
        """1研究だけの旧形式（channel_id・project_id等を直下に書く）を `studies` 1件として読む。"""
        fields = set(StudyChannel.model_fields)
        if isinstance(value, dict) and "studies" not in value and fields <= set(value):
            shared = {k: v for k, v in value.items() if k not in fields}
            return {**shared, "studies": [{k: value[k] for k in fields}]}
        return value

    @model_validator(mode="after")
    def distinct_studies(self):
        for key in ("channel_id", "project_id"):
            if len({getattr(study, key) for study in self.studies}) != len(self.studies):
                raise ValueError(f"研究ごとに別の{key}を指定してください")
        return self

    def dailies(self) -> list[DailySettings]:
        return [
            DailySettings(
                team_id=self.team_id,
                user_id=self.user_id,
                chat_codex=self.chat_codex,
                channel_id=study.channel_id,
                project_id=study.project_id,
                morning_time=study.morning_time,
                night_start=study.night_start,
                night_deadline=study.night_deadline,
            )
            for study in self.studies
        ]
