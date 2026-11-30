"""Cloudflare受付APIのHTTPクライアントと接続設定。"""

import json
import urllib.error
import urllib.parse
import urllib.request

from research_os.domain.models import settings
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical
from research_os.infrastructures import net
from research_os.infrastructures.config import credentials
from research_os.infrastructures.config.config_files import load_settings


def configuration(path) -> settings.BridgeConfig:
    return load_settings(settings.BridgeConfig, path, "接続設定")


class HTTPStatusError(ResearchError):
    def __init__(self, code):
        super().__init__(f"受付APIがHTTP {code}を返しました")
        self.code = code


class Client:
    def __init__(self, base_url, token, *, token_name="RESEARCH_OS_MAC_TOKEN"):
        if (
            not isinstance(token, str)
            or len(token) < 32
            or not token.isascii()
            or any(c.isspace() for c in token)
        ):
            raise ResearchError(f"{token_name}に32文字以上の秘密値を設定してください")
        self.base_url = base_url
        self.token = token
        # No redirects or environment proxy: do not forward authentication elsewhere.
        self.opener = net.opener(ignore_proxy_environment=True)

    def request(self, path, payload=None):
        req = urllib.request.Request(
            self.base_url + "/v1/" + path,
            data=None if payload is None else canonical(payload).encode(),
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "User-Agent": "ResearchOS/0.1",
            },
        )
        try:
            with self.opener.open(req, timeout=5) as response:
                raw = response.read(128 * 1024 + 1)
                if len(raw) > 128 * 1024:
                    raise ResearchError("受付API応答が上限を超えました")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ResearchError("受付API応答が不正です")
                return result
        except urllib.error.HTTPError as exc:
            exc.close()
            raise HTTPStatusError(exc.code) from None
        except (OSError, ValueError, urllib.error.URLError) as exc:
            # Never echo URLs, bearer tokens, remote bodies or exception details.
            raise ResearchError("受付APIの通信・認証・状態確認に失敗しました") from exc


def token_file(path):
    token = credentials.read_secret(path, label="tokenファイル", limit=512)
    # Validate using the same rules as HTTP authentication, without making a request.
    Client("http://127.0.0.1", token)
    return token
