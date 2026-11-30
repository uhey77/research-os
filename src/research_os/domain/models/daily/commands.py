"""Slack Dailyで本人が返信する決まった語句。登録・取消・マージの判断はCodexに任せない。"""

import re

REGISTER = re.compile(r"(登録|登録して|登録する|これで登録|登録お願いします)(ください)?[。!！]?")
CANCEL = re.compile(r"(取消|取り消し|取り消して|今夜は取消)(ください)?[。!！]?")
# 昨夜のPRが未マージでも、昨夜の変更を含めずに今夜のTaskを登録する。
FORCE_REGISTER = re.compile(
    r"(このまま登録|マージせずに登録|マージしないで登録)(して)?(ください)?[。!！]?"
)
MERGE = re.compile(r"(PRを)?(マージ|マージして|マージする)(ください|お願いします)?[。!！]?")


def is_command(pattern, text):
    return pattern.fullmatch(re.sub(r"\s+", "", text)) is not None
