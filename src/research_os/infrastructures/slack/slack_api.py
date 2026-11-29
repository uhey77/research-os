"""Slack Web API（Bot・Appトークン）の最小クライアント。

Incoming Webhook（slack.py）は送信専用で、返信を受け取れない。Slack上のDailyでは
Socket Modeで本人の返信を受け、Bot名義でスレッドに投稿する。
"""

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.infrastructures import net
from research_os.infrastructures.config import credentials

API = "https://slack.com/api/"
TOKEN_PATTERNS = {"bot": r"xoxb-[A-Za-z0-9-]{10,256}", "app": r"xapp-[A-Za-z0-9-]{10,256}"}


class SlackError(ResearchError):
    def __init__(self, message, *, code=None, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def token_path(store, kind):
    if kind not in TOKEN_PATTERNS:
        raise ResearchError("Slackトークンの種類が不正です")
    return credentials.secret_path(store, f"slack-{kind}.token")


def read_token(store, kind):
    token = credentials.read_secret(
        token_path(store, kind),
        label="Slackトークン",
        missing=f"Slackの{kind}トークンが未設定です。slack daily-configureを実行してください",
        limit=1024,
    )
    if not re.fullmatch(TOKEN_PATTERNS[kind], token):
        raise ResearchError("Slackトークンの形式が不正です")
    return token


class Client:
    def __init__(self, token, *, opener=None):
        if not any(re.fullmatch(p, token or "") for p in TOKEN_PATTERNS.values()):
            raise ResearchError("Slackトークンの形式が不正です")
        self.token = token
        self.opener = opener or net.opener()

    def call(self, method, payload=None, *, timeout=30, form=False):
        if not re.fullmatch(r"[a-z]+(\.[a-zA-Z]+)+", method):
            raise ResearchError("Slack APIのメソッド名が不正です")
        if form:
            # files.getUploadURLExternalなど、JSON本文を受け付けないメソッド用。
            data = urllib.parse.urlencode(payload or {}).encode()
            content_type = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(payload or {}, ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        request = urllib.request.Request(
            API + method,
            data=data,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": content_type},
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = json.loads(response.read(2 * 1024 * 1024))
        except urllib.error.HTTPError as exc:
            delay = exc.headers.get("Retry-After", "") if exc.headers else ""
            code = exc.code
            exc.close()
            # 応答本文・トークンはエラーに含めない。
            raise SlackError(
                f"Slack API {method}: HTTP {code}",
                code=f"http_{code}",
                retry_after=int(delay) if delay.isdecimal() else 0,
            ) from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise SlackError(f"Slack API {method}: 通信に失敗しました") from exc
        if not isinstance(body, dict):
            raise SlackError(f"Slack API {method}: 応答が不正です")
        if not body.get("ok"):
            error = str(body.get("error", "unknown"))[:80]
            raise SlackError(f"Slack API {method}: {error}", code=error)
        return body

    def post(self, channel, text, *, thread_ts=None, blocks=None):
        payload = {
            "channel": channel,
            "text": text,
            "unfurl_links": False,
            "unfurl_media": False,
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if blocks:
            payload["blocks"] = blocks
        return self.call("chat.postMessage", payload)["ts"]

    def upload(self, channel, path, *, thread_ts=None, title=None, comment=None):
        """ファイルをスレッドに添付する（files:writeが必要）。

        files.uploadは廃止予定のため、アップロード先URLを取得→送信→完了通知の3段階で行う。
        """
        content = Path(path).read_bytes()
        name = Path(path).name
        target = self.call(
            "files.getUploadURLExternal", {"filename": name, "length": len(content)}, form=True
        )
        url = target.get("upload_url", "")
        if not url.startswith("https://files.slack.com/"):
            raise SlackError("Slack API files.getUploadURLExternal: 応答が不正です")
        request = urllib.request.Request(url, data=content, method="POST")
        try:
            with self.opener.open(request, timeout=120) as response:
                response.read(4096)
        except (OSError, http.client.HTTPException) as exc:
            raise SlackError("Slackへのファイル送信に失敗しました") from exc
        payload = {
            "files": json.dumps([{"id": target["file_id"], "title": title or name}]),
            "channel_id": channel,
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if comment:
            payload["initial_comment"] = comment
        self.call("files.completeUploadExternal", payload, form=True)

    def update(self, channel, ts, text, *, blocks=None):
        payload = {"channel": channel, "ts": ts, "text": text}
        if blocks:
            payload["blocks"] = blocks
        self.call("chat.update", payload)

    def set_status(self, channel, thread_ts, status, loading_messages=None):
        """スレッドに「考え中」の表示を出す。返信を投稿すると自動で消える。"""
        payload = {"channel_id": channel, "thread_ts": thread_ts, "status": status}
        if loading_messages:
            payload["loading_messages"] = loading_messages
        self.call("assistant.threads.setStatus", payload)

    def socket_url(self):
        url = self.call("apps.connections.open")["url"]
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise SlackError("Socket ModeのURLが不正です")
        return url


def configure_tokens(store, team_id, *, bot=None, app=None, opener=None):
    """Bot・Appトークンを非表示入力で受け取り、疎通確認後に0600で保存する。"""
    import getpass

    from research_os.infrastructures.files import atomic_write

    bot = (
        bot if bot is not None else getpass.getpass("Bot User OAuth Token（xoxb-、非表示）: ")
    ).strip()
    app = (
        app if app is not None else getpass.getpass("App-Level Token（xapp-、非表示）: ")
    ).strip()
    for kind, value in (("bot", bot), ("app", app)):
        if not re.fullmatch(TOKEN_PATTERNS[kind], value):
            raise ResearchError(f"Slackの{kind}トークンの形式が不正です")
    identity = Client(bot, opener=opener).call("auth.test")
    if identity.get("team_id") != team_id:
        raise ResearchError("Botトークンのワークスペースが設定と一致しません")
    Client(app, opener=opener).socket_url()
    for kind, value in (("bot", bot), ("app", app)):
        path = token_path(store, kind)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, value.encode())
        os.chmod(path, 0o600)
    return {"configured": True, "team_id": team_id, "bot_user_id": identity.get("user_id")}


def markdown_blocks(text, mention=None):
    """標準のMarkdown（`- `の箇条書き・`**太字**`・見出し）をSlackで描画するブロック。

    markdownブロックはユーザーへのメンションに対応しないため、メンションは先頭の
    mrkdwnのsectionに分けて置く。`text`引数は通知・非対応クライアント向けの代替文になる。
    """
    blocks = []
    if mention:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<@{mention}>"}})
    blocks.append({"type": "markdown", "text": text})
    return blocks


def split_text(text, limit=3500):
    """Slackの1メッセージに収まる長さへ、段落・行の区切りを優先して分割する。"""
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            head, line = line[:limit], line[limit:]
            if current:
                chunks.append(current)
                current = ""
            chunks.append(head)
        candidate = current + ("\n" if current else "") + line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current or not chunks:
        chunks.append(current)
    return chunks
