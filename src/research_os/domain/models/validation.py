"""JSONの正規化・ハッシュ・入力値の検査。"""

import hashlib
import json
import re

from research_os.domain.models.errors import ResearchError


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parse_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ResearchError(f"JSONのキーが重複しています: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(data, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as exc:
        raise ResearchError(f"JSONを読み込めません: {exc}") from exc
    if not isinstance(value, dict):
        raise ResearchError("JSONの最上位はオブジェクトにしてください")
    return value


def require_text(value, label):
    if not isinstance(value, str) or not value.strip() or "<" in value or ">" in value:
        raise ResearchError(f"{label}: 空欄・未設定のプレースホルダーは使えません")
    return value


def identifier(value, label):
    require_text(value, label)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ResearchError(f"{label}: 英数字・ハイフン・アンダースコアの80文字以内にしてください")
    return value
